"""Fixed worker/QA capabilities. No shell interpolation of ticket content."""
import base64
import json
import os
import shlex
import subprocess
import stat
import tempfile
import time
import re
from pathlib import Path


from .delivery import TDD_SKILL_DIR
from .failures import DeliveryFailure, ReviewModelUnavailable, ReviewWorkerExited, provider_failure
from .review_routing import GEMINI_REVIEW_MODELS
from .worker_lifecycle import worker_active


SESSION_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


class QuotaExhausted(DeliveryFailure):
    """Provider explicitly reports exhausted credits or subscription quota."""
    def __init__(self, message=None):
        super().__init__('explicit_quota')


def quota_exhausted(message):
    text = message.lower()
    return any(marker in text for marker in (
        'individual quota reached', 'insufficient_quota', 'credit balance is too low',
        'insufficient credits', 'credits exhausted', 'usage limit reached',
        'exceeded your current quota',
    ))


REVIEW_SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'properties': {
        **{key: {'type': 'boolean'} for key in ('approved', 'criteria_met', 'simple', 'delivery_met')},
        'blocking_findings': {'type': 'array', 'items': {'type': 'string'}},
        'summary': {'type': 'string'},
        'dispositions': {
            'type': 'array',
            'items': {
                'type': 'object', 'additionalProperties': False,
                'properties': {
                    **{key: {'type': 'string'} for key in
                       ('finding_id', 'candidate_sha', 'requirements_identity',
                        'source_evidence', 'test_evidence')},
                    'status': {'type': 'string', 'enum': [
                        'confirmed defect', 'fixed with source/test evidence',
                        'source-demonstrated false positive', 'stale metadata',
                        'unresolved dispute']},
                },
                'required': ['finding_id', 'status', 'candidate_sha',
                             'requirements_identity', 'source_evidence', 'test_evidence'],
            },
        },
    },
    'required': ['approved', 'criteria_met', 'simple', 'delivery_met', 'blocking_findings', 'summary'],
}


def git(checkout, *args):
    # Candidate Git configuration cannot hide paths from policy or checkout checks.
    if args[:1] == ('diff',):
        args = ('diff','--ignore-submodules=none',*args[1:])
    elif args[:1] == ('status',):
        args = ('status','--ignore-submodules=none','--untracked-files=all',*args[1:])
    output = subprocess.check_output(['git','-c','core.hooksPath=/dev/null',
                                      '-c','core.fsmonitor=false',*args],cwd=checkout)
    if args[:1] == ('ls-files',) and '-z' in args:
        return output.decode()
    return output.decode().replace('\r\n','\n').replace('\r','\n').strip()


def review_workers_stopped(name, qa_host):
    """Fail closed when either worker host cannot establish container absence."""
    if not qa_host:
        return False
    inventory = ['docker','ps','--filter','name=^/'+name+'$','--format','{{.ID}}']
    for command in (inventory,['ssh','-o','BatchMode=yes','-o','ConnectTimeout=4',
                               '--',qa_host,shlex.join(inventory)]):
        try:
            live = subprocess.run(command,capture_output=True,text=True,timeout=6)
        except (OSError,subprocess.TimeoutExpired):
            return False
        if live.returncode or live.stdout.strip():
            return False
    return True


def docker_args(config, name, checkout, auth_dir, output_dir, read_only=False, *, coder_skill=False, inference_socket=None):
    args = ['docker','run','--rm','-i','--name',name,'--network','none',
            '--cpus','1.5','--memory','3g','--memory-swap','3g','--pids-limit','192',
            '--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
            '--user',str(os.getuid())+':'+str(os.getgid()),
            '--tmpfs','/tmp:rw,nosuid,nodev,size=512m',
            '--mount',f'type=bind,src={checkout},dst=/workspace'+(',readonly' if read_only else ''),
            '--mount',f'type=bind,src={checkout / ".git"},dst=/workspace/.git,readonly',
            '--mount',f'type=bind,src={auth_dir},dst=/home/worker',
            '--mount',f'type=bind,src={output_dir},dst=/output']
    if inference_socket:
        args.extend(['--mount', f'type=bind,src={inference_socket},dst=/run/local-inference.sock,readonly'])
    else:
        args.extend(['--mount', f'type=bind,src={config["proxy_dir"]},dst=/run/kodi-proxy,readonly'])
    if coder_skill:
        bundled = Path(__file__).resolve().parent / 'skills' / 'tdd'
        args.extend(['--mount', f'type=bind,src={bundled},dst={TDD_SKILL_DIR},readonly'])
    args.extend(['-e','PYTHONDONTWRITEBYTECODE=1',config['worker_image']])
    return args


class WorkerTimeout(DeliveryFailure):
    def __init__(self, message=None):
        super().__init__('execution_deadline')


def run_worker(config, checkout, job_dir, prompt, role, provider, on_usage=None,
               on_usage_event=None, usage_phase=None, context_revision=None):
    worker_active.set(False)
    if provider == 'codex' and config.get('codex_profile'):
        profile = config['codex_profile']
        selection = dict(profile, profile='routing', supported_efforts=[profile['effort']])
        from .profiles import validate_profile
        validate_profile(selection)
        config = dict(config, selected_coding_profile=selection)
    selection=config.get('selected_coding_profile', {'profile':'legacy'}) if role=='author' and provider=='codex' else {}
    provenance=None
    if role=='author' and provider=='codex':
        from .profiles import validate_profile
        if selection.get('profile') != 'legacy':
            validate_profile(selection)
        provenance={key:selection.get(key) for key in ('profile','model','effort')}
        provenance['requested_model']=provenance.pop('model')
        provenance.update(resolved_model=None, harness_version=None,
                          available_harness_version=config.get('codex_harness_version'),
                          family='openai')
        config=dict(config, author_provenance=provenance)
    observation = []
    started = time.monotonic()
    outcome = 'failed'
    def record(data, seconds):
        observation[:] = [data, seconds]
        if on_usage:
            on_usage(data, seconds)
    try:
        if context_revision is not None and (
                role != 'author' or provider not in ('codex', 'antigravity', 'qwen') or usage_phase not in ('recovery', 'rebase_conflict_repair')):
            raise ValueError('Committed context is only available for conflict recovery')
        result = _run_worker(config, checkout, job_dir, prompt, role, provider, record,
                             context_revision=context_revision)
        outcome = 'succeeded'
        return result
    except WorkerTimeout:
        outcome = 'timeout'
        raise
    finally:
        if on_usage_event:
            data, seconds = observation or [{'usage_unknown':True}, time.monotonic()-started]
            if provider == 'qwen':
                data = dict(data, prompt_tokens=data.get('input_tokens'), completion_tokens=data.get('output_tokens'))
            if provenance is not None:
                data=dict(data, author_provenance=dict(provenance))
            phase = usage_phase or ('review' if role == 'review' else 'coding')
            on_usage_event(data, seconds, {'phase':phase, 'outcome':outcome})


RESULT_MAX_BYTES = 1024 * 1024


def read_worker_result(directory_fd):
    """Open relative to the pinned mount root, never follow worker links."""
    try:
        fd = os.open('result.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=directory_fd)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > RESULT_MAX_BYTES:
                raise ValueError('Unexpected result object or size')
            data = stream.read(RESULT_MAX_BYTES + 1)
            if len(data) > RESULT_MAX_BYTES:
                raise ValueError('Result exceeds size limit')
            return data.decode('utf-8')
    except (OSError, ValueError):
        raise RuntimeError('Worker returned a missing, unsafe or oversized result') from None


def _run_worker(config, checkout, job_dir, prompt, role, provider, on_usage=None,
                context_revision=None):
    # Only this fresh directory is writable through /output. Its parent and all
    # host evidence remain outside the worker's mounts, including on retries.
    output = Path(tempfile.mkdtemp(prefix=role+'-worker-', dir=job_dir))
    evidence_root = job_dir/(role+'-evidence')
    evidence_root.mkdir(exist_ok=True, mode=0o700)
    evidence = Path(tempfile.mkdtemp(prefix='attempt-', dir=evidence_root))
    (evidence/'worker-output.txt').write_text(output.name)
    directory_fd = os.open(output, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        return _invoke_worker(config, checkout, job_dir, prompt, role, provider,
                              output, evidence, directory_fd, on_usage,
                              context_revision=context_revision)
    finally:
        os.close(directory_fd)


def _invoke_worker(config, checkout, job_dir, prompt, role, provider,
                   output, evidence, directory_fd, on_usage=None, context_revision=None):
    from .workspace import context_text
    if role != 'triage' and not config.get('review_reference_in_prompt', False):
        prompt += context_text(checkout, revision=context_revision)
    # Dedicated auth directories contain only this provider's selected login.
    name = 'kodi-'+role+'-'+job_dir.name
    local = provider in ('qwen', 'local_review')
    socket = None
    if local:
        prefix = 'local_qwen' if provider == 'qwen' else 'local_review'
        socket = Path(config[prefix + '_socket'])
        if not socket.is_absolute() or not socket.is_socket():
            raise ValueError('Local inference requires a dedicated inference socket')
        auth_dir = Path(tempfile.mkdtemp(prefix='local-home-', dir=job_dir))
        (auth_dir / '.codex').mkdir(mode=0o700)
    else:
        auth_dir = Path(config['state_dir'])/'auth'/provider
        auth_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    args = docker_args(config,name,checkout,auth_dir,output,role in ('review', 'triage', 'report'),
                       inference_socket=socket,
                       coder_skill=role == 'author' and provider == 'codex' and context_revision is None)
    if role == 'author':
        from .agent import library
        args[-1:-1] = library(config)
    ticket = None
    if provider == 'codex' or local:
        selection=config.get('codex_profile') or config.get('selected_coding_profile',{'profile':'legacy'})
        provenance=config.get('author_provenance')
        version_path=output/'codex-version.txt'
        # Reused attempt directories must never supply a previous run's version.
        version_path.unlink(missing_ok=True)
        command = ['codex','exec','--ignore-user-config','--ignore-rules',
                   '--dangerously-bypass-approvals-and-sandbox','--ephemeral','--json',
                   '-o','/output/result.json','-']
        if (provider == 'codex' and role == 'author' and context_revision is None
                and config.get('_ticket_thread')):
            from .ticket_thread import TicketThread
            ticket = TicketThread(job_dir, config['_ticket_thread'])
            ticket.configure(args, command)
        if role == 'triage' and config.get('planning_schema'):
            (output/'plan-schema.json').write_text(json.dumps(config['planning_schema']))
            command[2:2] = ['--output-schema', '/output/plan-schema.json']
        if local:
            command[2:2] = ['--model', config[prefix + '_model'], '-c', 'model_provider="local_inference"',
                             '-c', 'model_providers.local_inference.name="Local inference"',
                             '-c', 'model_providers.local_inference.base_url="http://127.0.0.1:8080/v1"',
                             '-c', 'model_providers.local_inference.wire_api="responses"']
            if provider == 'qwen' and config.get('local_qwen_effort'):
                command[2:2] = ['-c', 'model_reasoning_effort='+json.dumps(config['local_qwen_effort'])]
            command = ['sh','-c','socat TCP-LISTEN:8080,bind=127.0.0.1,reuseaddr,fork UNIX-CONNECT:/run/local-inference.sock & exec "$@"','local-worker',*command]
        elif selection.get('model'):
            command[2:2]=['--model',selection['model'],'--config',
                          'model_reasoning_effort='+json.dumps(selection['effort'])]
        if provenance is not None and not selection.get('model'):
            helper = Path(__file__).with_name('codex_default.py').resolve()
            args[-1:-1] = ['--mount', f'type=bind,src={helper},dst=/run/kodi-codex-default.py,readonly']
            command = ['python3','-I','/run/kodi-codex-default.py',*command]
        if provenance is not None:
            # Probe the executable in the actual worker container, then replace
            # the shell with that same executable. Ticket content stays on stdin.
            command=['sh','-c',
                     'codex --version > /output/codex-version.txt && exec "$@"',
                     'kodi-codex',*command]
    elif provider=='gemini':
        command = ['gemini','--approval-mode','yolo','--output-format','json','-p',prompt]
    elif provider=='antigravity':
        model=config.get('antigravity_model',GEMINI_REVIEW_MODELS[0])
        if role not in ('author','report','review') or not isinstance(model,str) or not model.startswith('gemini-'):
            raise ValueError('Antigravity reviewer requires a pinned Gemini model')
        command=['agy','--input-format','stream-json','--output-format','stream-json',
                 '--disable-slash-commands','--dangerously-skip-permissions','--model',model,
                 '--print-timeout',str(config.get('worker_timeout',900))+'s']
        schema = REVIEW_SCHEMA if role == 'review' else {
            'type': 'object', 'properties': {
                **{key: {'type': 'string'} for key in ('summary', 'delivery_status', 'status', 'category',
                                                       'context', 'question', 'no_change_reason', 'task_type')},
                **{key: {'type': 'array', 'items': {'type': 'string'}} for key in
                   ('test_steps', 'acceptance_evidence', 'behavioral_evidence', 'previews')},
                'no_change': {'type': 'boolean'}}}
        command.extend(['--json-schema', json.dumps(schema)])
        session = config.get('review_session') if role == 'review' else None
        if isinstance(session,str) and SESSION_ID.fullmatch(session):
            history = auth_dir/'.gemini/antigravity-cli/conversations'/(session+'.db')
            if not history.is_symlink() and history.is_file():
                command.extend(['--conversation', session])
    else:
        raise ValueError('Unknown coding harness')
    def record_default(stderr):
        if provider == 'codex' and provenance is not None and not selection.get('model'):
            from .codex_default import MODEL_ID, PIN_MARKER
            for line in stderr.splitlines():
                if line.startswith(PIN_MARKER):
                    pin = line[len(PIN_MARKER):]
                    if MODEL_ID.fullmatch(pin):
                        provenance['requested_model'] = pin
                        provenance['selection_source'] = 'account_default'
                    break

    result_path = output/'result.json'
    result_path.unlink(missing_ok=True)
    started = time.monotonic()
    timed_out = None
    try:
        worker_active.set(True)
        result = subprocess.run(args+command,input=(json.dumps({'event':'user','message':{'content':prompt}})+'\n'
                   if provider=='antigravity' else prompt if provider == 'codex' or local else None),
            text=True,capture_output=True,timeout=config.get('worker_timeout',900))
        record_default(result.stderr)
        # docker run propagates the container exit code. 125-127 and a
        # signalled CLI may describe a launcher failure, so keep those uncertain.
        if 0 <= result.returncode < 125:
            worker_active.set(False)
    except subprocess.TimeoutExpired as error:
        timed_out = WorkerTimeout()
        stderr = error.stderr or ''
        record_default(stderr.decode(errors='replace') if isinstance(stderr,bytes) else stderr)
        for filename, data in (('events.jsonl', error.stdout), ('stderr.log', error.stderr)):
            (evidence/filename).write_bytes(data.encode() if isinstance(data, str) else data or b'')
        if on_usage: on_usage({'usage_unknown':True,'error':'timeout'},time.monotonic()-started)
        raise timed_out from None
    finally:
        cleanup = subprocess.run(['docker','rm','-f',name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        if timed_out and role == 'author' and cleanup.returncode == 0:
            worker_active.set(False)
            timed_out.stopped = True
        if provider=='codex' and provenance is not None:
            try:
                fd = os.open('codex-version.txt', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=directory_fd)
                with os.fdopen(fd, 'rb') as stream:
                    info = os.fstat(stream.fileno())
                    if stat.S_ISREG(info.st_mode) and info.st_size <= 100:
                        version = stream.read(101).decode('utf-8', errors='replace').strip()
                        if len(version) <= 100 and version.startswith('codex-cli '):
                            provenance['harness_version'] = version
            except OSError:
                pass
    (evidence/'events.jsonl').write_text(result.stdout)
    (evidence/'stderr.log').write_text(result.stderr)
    usage={}
    if provider == 'codex' or local:
        for line in result.stdout.splitlines():
            try:
                event=json.loads(line)
                if event.get('usage'): usage=event['usage']
                metadata=(event.get('payload',{}) if event.get('type')=='session_meta' else
                          event if event.get('type') in ('thread.started','turn.started','turn_context') else {})
                if provenance is not None and isinstance(metadata,dict) and isinstance(metadata.get('model'),str):
                    provenance['resolved_model']=metadata['model']
            except json.JSONDecodeError: pass
        if on_usage: on_usage(usage or {'usage_unknown':True},time.monotonic()-started)
        if result.returncode:
            from .recovery import TransientError, transient
            if any(code in result.stderr+result.stdout for code in
                   ('refresh_token_reused','token_expired','workspace routing discovery unauthorized (401)')):
                raise DeliveryFailure('http_401')
            if transient(result.stderr+'\n'+result.stdout):
                raise provider_failure(result.stderr+'\n'+result.stdout)
            raise provider_failure(result.stderr)
        final=read_worker_result(directory_fd)
    elif provider=='antigravity':
        if len(result.stdout.encode('utf-8')) > RESULT_MAX_BYTES:
            if on_usage: on_usage({'usage_unknown':True},time.monotonic()-started)
            raise RuntimeError('Worker result exceeds size limit')
        envelope=None
        conversation=None
        try:
            for line in result.stdout.splitlines():
                event=json.loads(line)
                if not isinstance(event,dict): raise ValueError('Invalid stream event')
                if event.get('event')=='init':
                    conversation=event.get('conversation_id')
                if event.get('event')=='result': envelope=event['result']
            if not isinstance(envelope,dict): raise ValueError('Missing result')
        except (ValueError,KeyError,TypeError):
            if on_usage: on_usage({'usage_unknown':True},time.monotonic()-started)
            from .recovery import TransientError, transient
            if quota_exhausted(result.stderr):
                raise QuotaExhausted('Primary reviewer quota exhausted')
            if transient(result.stderr+'\n'+result.stdout):
                raise provider_failure(result.stderr+'\n'+result.stdout)
            raise RuntimeError('Antigravity returned an unreadable result') from None
        usage=envelope.get('usage',{})
        if on_usage: on_usage(usage or {'usage_unknown':True},time.monotonic()-started)
        if result.returncode or envelope.get('status')!='SUCCESS' or envelope.get('denied_actions'):
            from .recovery import TransientError, transient
            if (envelope.get('status') == 'ERROR' and envelope.get('num_turns') == 0
                    and not envelope.get('denied_actions') and not envelope.get('structured_output')
                    and str(envelope.get('error', '')).startswith(f'invalid model selection (--model "{model}"')):
                raise ReviewModelUnavailable()
            if not envelope.get('denied_actions') and quota_exhausted(result.stderr):
                raise QuotaExhausted('Primary reviewer quota exhausted')
            if (envelope.get('status') == 'ERROR' and not envelope.get('denied_actions')
                    and result.returncode not in (125,126,127) and result.returncode >= 0):
                # A final harness response bounds the provider attempt. Confirm separately
                # that Docker can inventory workers and no matching container is running.
                if review_workers_stopped(name,config.get('qa_host')):
                    reason = provider_failure(result.stderr+'\n'+str(envelope.get('error','')))
                    raise ReviewWorkerExited(reason.signal)
            if not envelope.get('denied_actions') and transient(result.stderr+'\n'+result.stdout):
                raise provider_failure(result.stderr+'\n'+result.stdout)
            raise RuntimeError('Antigravity review failed; inspect its local logs')
        value=envelope.get('structured_output')
        if not isinstance(value,dict):
            raise RuntimeError('Antigravity returned no structured result')
        usage=dict(usage)
        usage.pop('review_session',None)
        if isinstance(conversation,str) and SESSION_ID.fullmatch(conversation) and conversation == envelope.get('conversation_id'):
            usage['review_session']=conversation
        return value,usage,time.monotonic()-started
    else:
        if len(result.stdout.encode('utf-8')) > RESULT_MAX_BYTES:
            if on_usage: on_usage({'usage_unknown':True},time.monotonic()-started)
            raise RuntimeError('Worker result exceeds size limit')
        try: envelope=json.loads(result.stdout)
        except json.JSONDecodeError:
            if on_usage: on_usage({'usage_unknown':True},time.monotonic()-started)
            raise RuntimeError('Gemini returned an unreadable result') from None
        final=envelope.get('response',''); usage=envelope.get('stats',{})
        if on_usage: on_usage(usage or {'usage_unknown':True},time.monotonic()-started)
        if result.returncode: raise provider_failure(result.stderr)
    final=final.strip()
    if final.startswith('```'): final='\n'.join(final.splitlines()[1:-1])
    value = json.loads(final)
    if ticket is not None:
        ticket.confirm(result.stdout)
    (evidence/'result.json').write_text(json.dumps(value))
    return value,usage,time.monotonic()-started


def qa(config, checkout, sha, suite):
    worker_active.set(False)
    archive = checkout.parent/(sha+'.tar')
    with archive.open('wb') as stream:
        subprocess.run(['git','archive','--format=tar',sha],cwd=checkout,stdout=stream,check=True)
    limit=config.get('qa_archive_max_bytes',50*1024*1024)
    if type(limit) is not int or not 1 <= limit <= 512*1024*1024:
        archive.unlink(missing_ok=True)
        raise ValueError('Invalid operator QA archive bound')
    if archive.stat().st_size>limit:
        archive.unlink(missing_ok=True)
        raise RuntimeError('Source archive exceeds operator QA limit')
    host=config['qa_host']
    transfer=subprocess.run(['scp','-q','-o','BatchMode=yes','-o','ConnectTimeout=10',str(archive),
                    host+':.local/state/omiro-qa/incoming/'+sha+'.tar'],capture_output=True,timeout=60)
    if transfer.returncode:
        from .recovery import TransientError, transient
        if transient(transfer.stderr.decode(errors='replace')):
            raise TransientError('Independent QA transfer temporarily unavailable')
        raise RuntimeError('Independent QA transfer failed; inspect remote access')
    payload=base64.b64encode(json.dumps({'sha':sha,'suite':suite}).encode()).decode()
    worker_active.set(True)
    result=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=10',host,
                           'python3 .local/lib/omiro-dev/qa_remote.py '+payload],
                          capture_output=True,text=True,timeout=660)
    archive.unlink(missing_ok=True)
    if result.returncode:
        # A failed transport never supplies passing QA. Honor only bounded,
        # commit-bound failure signals from the independent helper.
        try:
            failed = json.loads(result.stdout)
        except (ValueError, TypeError):
            failed = None
        if (isinstance(failed, dict) and failed.get('sha') == sha
                and failed.get('passed') is False
                and failed.get('failure_signal') in
                ('oom_event', 'execution_deadline', 'test_diagnostic')):
            worker_active.set(False)
            raise DeliveryFailure(failed['failure_signal'])
        from .recovery import TransientError, transient
        if transient(result.stderr): raise TransientError('Independent QA host temporarily unavailable')
        raise RuntimeError('Independent QA host failed; inspect remote setup')
    worker_active.set(False)
    evidence=json.loads(result.stdout)
    if evidence.get('sha')!=sha: raise RuntimeError('QA evidence commit mismatch')
    evidence['suite']=suite
    return evidence
