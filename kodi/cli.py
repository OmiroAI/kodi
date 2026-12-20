import argparse
import json
import subprocess
import time
from pathlib import Path

from .coordinator import Coordinator
from .egress import serve
from .notify import send
from . import github
from .usage import usage_summary, usage_report

DEFAULT_CONFIG=Path.home()/'.config/omiro-dev/config.json'


def main():
    parser=argparse.ArgumentParser(description='Kodi: sandboxed development, human-approved merges')
    parser.add_argument('--config',type=Path,default=DEFAULT_CONFIG)
    sub=parser.add_subparsers(dest='command',required=True)
    for name in ('doctor','bootstrap','tick','serve','list','sync'): sub.add_parser(name)
    activity=sub.add_parser('sync-usage', help='Bounded dashboard usage backfill and retry')
    activity.add_argument('--limit', type=int, choices=range(1,101), default=100, metavar='1..100')
    activity.add_argument('--status', action='store_true')
    usage=sub.add_parser('usage')
    grouping=usage.add_mutually_exclusive_group()
    grouping.add_argument('--summary',action='store_true')
    grouping.add_argument('--daily',action='store_true')
    grouping.add_argument('--tasks',action='store_true')
    proxy=sub.add_parser('proxy'); proxy.add_argument('socket')
    enqueue=sub.add_parser('enqueue'); enqueue.add_argument('--repo',required=True)
    enqueue.add_argument('--title',required=True); enqueue.add_argument('--requirements-file',type=Path,required=True)
    enqueue.add_argument('--external-id',required=True)
    failure=sub.add_parser('link-failure', help='Record confirmed upstream work from private host evidence')
    failure.add_argument('job', type=int)
    failure.add_argument('--identity', required=True)
    failure.add_argument('--evidence-file', type=Path, required=True)
    publish=sub.add_parser('publish'); publish.add_argument('job',type=int)
    submit=sub.add_parser('submit-pr',help='Run independent acceptance for an existing workspace PR')
    submit.add_argument('--repo',required=True)
    submit.add_argument('--checkout',type=Path,required=True)
    submit.add_argument('--pr-url',required=True)
    submit.add_argument('--title',required=True)
    submit.add_argument('--requirements-file',type=Path,required=True)
    submit.add_argument('--report-file',type=Path,required=True)
    intake=sub.add_parser('intake-prs',help='Submit external PRs for an operator-enabled repository')
    intake.add_argument('--repo',required=True)
    notify=sub.add_parser('notify'); notify.add_argument('text')
    recovery=sub.add_parser('recover', help='Host-only scoped retained-candidate recovery')
    recovery.add_argument('action', choices=('preview','authorize','apply','track'))
    recovery.add_argument('job', type=int)
    recovery.add_argument('--stage', choices=('qa','review','merge-intent'), default='review')
    recovery.add_argument('--marker', type=int)
    recovery.add_argument('--digest', default='')
    recovery.add_argument('--owner-reference', default='')
    control=sub.add_parser('job-control', help='Inspect and control retained checkpoints')
    control.add_argument('action', choices=('inspect','pause','reconcile','resume','prioritize','inspect-incomplete','resume-incomplete'))
    control.add_argument('job', type=int)
    control.add_argument('--digest', default='')
    control.add_argument('--owner-reference', default='')
    control.add_argument('--self-repair-dependency', type=int)
    control.add_argument('--extra-turns', type=int, choices=range(1,6), default=0, help='One-time provider-bound recovery after budget exhaustion')
    control.add_argument('--diagnosis', default='', help='Non-secret diagnostic evidence for resume-incomplete')
    dashboard=sub.add_parser('dashboard', help='Serve the native Kodi operator dashboard')
    dashboard.add_argument('--host', default='127.0.0.1')
    dashboard.add_argument('--port', type=int, default=8810)
    dashboard.add_argument('--demo', action='store_true', help='Use isolated fictional data; no operator ledger or workers')
    migrate=sub.add_parser('dashboard-import', help='Preview or copy existing board task identities; does not switch services')
    migrate.add_argument('--apply', action='store_true')
    args=parser.parse_args()
    if args.command=='proxy': serve(args.socket); return
    if args.command=='dashboard' and args.demo:
        import tempfile
        from .dashboard_demo import seed
        from .dashboard import serve as serve_dashboard
        with tempfile.TemporaryDirectory(prefix='kodi-dashboard-demo-') as temporary:
            serve_dashboard(seed(Path(temporary)), args.host, args.port, demo=True)
        return
    config=json.loads(args.config.read_text())
    if args.command=='dashboard':
        from .dashboard import serve as serve_dashboard
        serve_dashboard(config,args.host,args.port)
        return
    if args.command=='dashboard-import':
        from .native_board import NativeBoard
        from .board import Board
        from .delivery_lock import acquire
        if config.get('board_backend','kandev') != 'kandev':
            raise ValueError('Import before selecting the native backend')
        source=Board(config['board_url'])
        with acquire(config['state_dir'], 'native dashboard import'):
            tasks=source.tasks(config['board'])
            # Dry-run does not initialize any native tables or alter jobs.
            if args.apply:
                from .store import Store
                store=Store(Path(config['state_dir'])/'kodi.sqlite', read_only=True)
                try:
                    if (store.db.execute("SELECT 1 FROM invocations WHERE status='running'").fetchone()
                            or store.db.execute('SELECT 1 FROM capacity_claims WHERE released IS NULL').fetchone()):
                        raise ValueError('Wait for retained executors and capacity claims before migration')
                finally:
                    store.db.close()
                result=NativeBoard(config).import_tasks(config['board'],tasks,apply=True)
            else:
                result=NativeBoard.import_plan(config['board'],tasks)
            print(json.dumps(result))
        return
    if args.command=='intake-prs':
        from .pr_intake import scan
        results=scan(config,args.repo)
        print(json.dumps(results))
        if any(r['status'] in ('failed-needs-inspection','interrupted-needs-inspection','missing-requirements') for r in results):
            raise SystemExit(1)
        return
    if args.command=='recover' and args.action=='preview':
        # Opening a preview must not initialize/migrate state or create WAL files.
        from types import SimpleNamespace
        from .store import Store
        from .host_recovery import preview
        coordinator=SimpleNamespace(
            config=config,
            store=Store(Path(config['state_dir'])/'kodi.sqlite', read_only=True),
            job_branch=Coordinator.job_branch)
        if args.stage == 'merge-intent':
            from .merge_recovery import preview
            if args.marker is None: parser.error('--marker is required for merge-intent recovery')
        try: print(json.dumps(preview(coordinator,args.job,args.marker if args.stage == 'merge-intent' else args.stage)))
        finally: coordinator.store.db.close()
        return
    coordinator=Coordinator(config)
    if args.command=='job-control':
        from .job_control import inspect, control
        if args.action in ('inspect-incomplete','resume-incomplete'):
            from . import incomplete
            from .delivery_lock import acquire
            with acquire(config['state_dir'], 'operator '+args.action, args.job):
                if args.action == 'inspect-incomplete':
                    print(json.dumps(incomplete.preview(coordinator,args.job,extra_turns=args.extra_turns)))
                else:
                    incomplete.resume(coordinator,args.job,args.digest,args.owner_reference,args.diagnosis,extra_turns=args.extra_turns)
            return
        if args.action != 'inspect':
            from .delivery_lock import acquire
            with acquire(config['state_dir'], 'operator '+args.action, args.job):
                control(coordinator.store,args.job,args.action,args.digest,args.owner_reference,args.self_repair_dependency)
        print(json.dumps(inspect(coordinator.store,args.job)))
    elif args.command=='recover':
        from .host_recovery import authorize, apply, track
        stage = args.stage
        if stage == 'merge-intent':
            from .merge_recovery import authorize, apply
            if args.marker is None or args.action == 'track': parser.error('merge-intent requires one --marker and preview/authorize/apply')
            stage = args.marker
        if args.action=='authorize':
            authorize(coordinator,args.job,stage,args.digest,args.owner_reference)
            print(json.dumps({'authorized':args.job}))
        elif args.action=='track':
            print(json.dumps({'board_id':track(coordinator,args.job)}))
        else: print(json.dumps(apply(coordinator,args.job,stage,args.digest)))
    elif args.command=='doctor':
        print('GitHub publisher:', 'App authenticated' if github.authenticated() else 'dedicated App required')
        for provider in ['codex','gemini']:
            root=Path(config['state_dir'])/'auth'/provider
            found=bool(list(root.glob('.codex/auth.json'))) if provider=='codex' else bool(list(root.glob('.gemini/oauth_creds.json')))
            print(provider+':','dedicated login present' if found else 'dedicated login required')
        print('Antigravity: dedicated account login must be verified with a sandbox review pilot')
        print('Reviewer:',config.get('reviewer','antigravity'))
        print('QA host:',config['qa_host'])
        print('Dashboard:',config.get('public_url','localhost only'))
        print('Paid API fallback: disabled')
    elif args.command=='bootstrap':
        config['board']=coordinator.board.bootstrap()
        args.config.write_text(json.dumps(config,indent=2)+'\n'); args.config.chmod(0o600)
        print('Development workspace and delivery workflow configured')
    elif args.command=='enqueue':
        job=coordinator.store.enqueue(args.external_id,args.repo,args.title,args.requirements_file.read_text())
        print('Queued job',job['id'])
    elif args.command=='link-failure':
        print(json.dumps(coordinator.store.link_failure(args.job, args.identity,
            json.loads(args.evidence_file.read_text()))))
    elif args.command=='list':
        for row in coordinator.store.db.execute('SELECT * FROM jobs ORDER BY id'):
            status={key: row[key] for key in ('id','title','state','attempt','pr_url','error')}
            from .delivery_lock import status as lock_status
            from .job_control import inspect
            status['delivery_lock']=lock_status(config['state_dir'])
            status['operator_control']=inspect(coordinator.store,row['id'])
            status['delivery_ownership']=coordinator.store.delivery_ownership(row)
            status['dependency_blockers']=coordinator.dependency_blockers(row)
            owner=coordinator.store.repository_blocker(row) if row['state']=='queued' else None
            status['repository_wait'] = ({'repo': row['repo'], 'task': owner['id'],
                'reason': 'Earlier coding ownership retained until merge, cancellation or PR closure; reconcile uncertain operations.'} if owner else None)
            status['upstream_failures']=coordinator.store.linked_failures(row['id'])
            status['invocation']=coordinator.store.invocation_status(row['id'])
            from .capacity import displayed_limits, status as capacity_status
            status['capacity']={**capacity_status(coordinator.store,row['id'],coordinator.config), 'limits': displayed_limits(coordinator.config)}
            print(json.dumps(status))
    elif args.command=='sync-usage':
        if args.status:
            from .activity import ActivitySync
            print(json.dumps(ActivitySync(coordinator.store, coordinator.board).status()))
        else:
            print(json.dumps(coordinator.sync_activity(args.limit)))
    elif args.command=='usage':
        rows=coordinator.store.db.execute('SELECT job,provider,model,data,seconds FROM usage ORDER BY id')
        if args.daily or args.tasks:
            print(json.dumps(usage_report(coordinator.store, 'daily' if args.daily else 'tasks')))
        elif args.summary:
            print(json.dumps(usage_summary(rows)))
        else:
            for row in rows:
                print(json.dumps(dict(row)))
    elif args.command=='notify': send(config['telegram_env'],args.text); print('Notification delivered')
    elif args.command=='publish': coordinator.publish_control(args.job)
    elif args.command=='submit-pr':
        from .submission import submit_pr
        job=submit_pr(coordinator,args.repo,args.checkout,args.pr_url,args.title,
                      args.requirements_file.read_text(),json.loads(args.report_file.read_text()))
        print(json.dumps({'job':job['id'],'state':job['state'],'commit':job['commit_sha'],'pr_url':job['pr_url']}))
    elif args.command=='sync': coordinator.sync()
    elif args.command=='tick': coordinator.tick()
    elif args.command=='serve':
        from .dashboard import start_embedded
        start_embedded(config)
        # Durable invocations retain ownership across restart. Unknown liveness
        # requires inspection, never replacement or implicit budget reset.
        from .telegram_control import start
        start(config)
        while True:
            try: coordinator.tick()
            except Exception as error: print('Coordinator cycle failed:',type(error).__name__,flush=True)
            time.sleep(30)


if __name__=='__main__': main()
