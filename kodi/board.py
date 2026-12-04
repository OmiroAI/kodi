"""Adapter for the pinned Kandev HTTP API; the dashboard never starts agents."""
import json
from urllib.request import Request, urlopen


def permits_stage(coordinator, job, stage):
    settings = coordinator.config.get('board')
    if not job['board_id'] or not settings or coordinator.config.get('board_backend') == 'native':
        return True
    matches = [task for task in coordinator.board.tasks(settings) if task['id'] == job['board_id']]
    expected = settings['steps'].get(stage)
    return (expected is not None and len(matches) == 1 and matches[0].get('workflow_step_id') == expected
            and (matches[0].get('description') or '').split('\n\n---\nKodi status:')[0] == job['requirements'])


class Board:
    def __init__(self, url):
        self.url = url.rstrip('/')

    def request(self, path, data=None, method=None):
        request = Request(self.url+'/api/v1'+path,
                          data=json.dumps(data).encode() if data is not None else None,
                          headers={'Content-Type':'application/json'}, method=method)
        with urlopen(request, timeout=15) as response:
            return json.load(response)

    def bootstrap(self):
        workspaces = self.request('/workspaces')
        if isinstance(workspaces, dict): workspaces = workspaces.get('workspaces', [])
        workspace = next((w for w in workspaces if w['name']=='Kodi'), None)
        if not workspace:
            workspace = self.request('/workspaces', {'name':'Kodi',
                'description':'Kodi coordinates Docker workers. Move a task to Ready to queue it. Human approves every merge.'})
        workspace_id = workspace['id']
        workflows = self.request('/workspaces/'+workspace_id+'/workflows')
        if isinstance(workflows, dict): workflows = workflows.get('workflows', [])
        workflow = next((w for w in workflows if w['name']=='Kodi delivery'), None)
        if not workflow:
            workflow = self.request('/workflows', {'workspace_id':workspace_id,'name':'Kodi delivery',
                'description':'Backlog → Ready → Coding → QA → Review → Human review. Owner approval required before merging.'})
        workflow_id = workflow['id']
        steps = self.request('/workflows/'+workflow_id+'/workflow/steps')
        if isinstance(steps, dict): steps = steps.get('steps') or []
        steps = steps or []
        by_name = {s['name']:s['id'] for s in steps}
        next_position=max((s.get('position',0) for s in steps),default=-1)+1
        for i, name in enumerate(['Backlog','Ready','Needs input','Coding','QA','Review','Human review','Blocked','Done']):
            if name not in by_name:
                step = self.request('/workflow/steps', {'workflow_id':workflow_id, 'name':name,
                                                        'position':next_position if steps else i, 'allow_manual_move':True})
                by_name[name] = step['id']
                next_position+=1
        return {'workspace':workspace_id, 'workflow':workflow_id, 'steps':by_name}

    def create(self, settings, title, description, external_id, repository_id=None):
        payload={'workspace_id':settings['workspace'], 'workflow_id':settings['workflow'],
            'workflow_step_id':settings['steps']['Backlog'], 'title':title[:60],'description':description,
            'external_id':external_id, 'start_agent':False, 'prepare_session':False, 'autopilot':False}
        if repository_id:payload['repositories']=[{'repository_id':repository_id,'base_branch':'main'}]
        return self.request('/tasks',payload)

    def move(self, settings, task_id, name):
        return self.request('/tasks/'+task_id+'/move', {'workflow_id':settings['workflow'],
            'workflow_step_id':settings['steps'][name], 'position':0})

    def tasks(self, settings):
        result = self.request('/workflows/'+settings['workflow']+'/tasks')
        return (result.get('tasks') or []) if isinstance(result, dict) else (result or [])

    def repositories(self, settings):
        result = self.request('/workspaces/'+settings['workspace']+'/repositories')
        return (result.get('repositories') or []) if isinstance(result, dict) else (result or [])

    def description(self, task_id, text):
        return self.request('/tasks/'+task_id, {'description':text}, method='PATCH')

    def _activity_request(self, path, timeout, data=None):
        # Separate bounded protocol from the legacy task-description adapter.
        request = Request(self.url+'/api/v1'+path,
            data=json.dumps(data).encode() if data is not None else None,
            headers={'Content-Type':'application/json'})
        with urlopen(request, timeout=max(0.001, min(timeout, 5))) as response:
            expected = (200, 201) if data is not None else (200,)
            if response.status not in expected or response.headers.get_content_type() != 'application/json':
                raise ValueError('Invalid activity response')
            raw = response.read(16385)
            if len(raw) > 16384:
                raise ValueError('Oversized activity response')
            return json.loads(raw)

    def activity_supported(self, workspace, timeout):
        from urllib.parse import quote
        result = self._activity_request('/workspaces/'+quote(workspace, safe='')+
            '/stats/usage?range=week&source=external&limit=1', timeout)
        return isinstance(result, dict) and 'totals' in result and 'daily' in result

    def external_activity(self, task_id, payload, timeout):
        from urllib.parse import quote
        result = self._activity_request('/tasks/'+quote(task_id, safe='')+'/external-activity', timeout, payload)
        if not isinstance(result, dict) or not isinstance(result.get('id'), str) or not result['id'] or type(result.get('created')) is not bool:
            raise ValueError('Invalid activity receipt')
        return result
