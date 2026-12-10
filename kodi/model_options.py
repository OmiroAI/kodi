"""Repository policy from the private operator catalog."""
import json


def author_provider(config, job):
    repo = config.get('repos', {}).get(dict(job).get('repo'), {})
    private = repo.get('superprivate', False)
    if type(private) is not bool:
        raise ValueError('superprivate must be boolean')
    if private:
        return 'qwen'
    provider = repo.get('coding_provider', 'codex')
    if provider not in ('codex', 'antigravity'):
        raise ValueError('Unknown coding provider')
    return provider


def bind_author(config, store, job):
    provider = author_provider(config, job)
    prior = recorded_author(store, job)
    if prior and prior != provider:
        raise ValueError('Repository author policy changed during job')
    if not prior and provider != 'codex' and (dict(job).get('attempt') or dict(job).get('commit_sha')):
        raise ValueError('Existing candidate lacks recorded author identity')
    if not prior:
        store.evidence(job['id'], '', 'author_provider', {'provider': provider})
    return provider


def recorded_author(store, job):
    if 'id' not in job.keys() or 'repo' not in job.keys():
        return None
    row = store.db.execute("SELECT data FROM evidence WHERE job=? AND kind='author_provider' ORDER BY id LIMIT 1",
                           (job['id'],)).fetchone()
    return json.loads(row['data'])['provider'] if row else None


def worker_model(config, provider):
    if provider == 'antigravity':
        from .review_routing import GEMINI_REVIEW_MODELS
        return config.get('antigravity_model', GEMINI_REVIEW_MODELS[0])
    if provider == 'qwen':
        return config['local_qwen_model']
    return (config.get('codex_profile') or config.get('selected_coding_profile', {})).get('model') or 'unknown'


def independent_provider(config, store, job):
    author = recorded_author(store, job)
    if author == 'qwen' or author_provider(config, job) == 'qwen':
        if author != 'qwen':
            raise ValueError('Superprivate review requires recorded local authorship')
        if config.get('local_review_family') not in ('llama', 'mistral', 'gemma'):
            raise ValueError('Superprivate review requires an independent local model family')
        if not config.get('local_review_model') or config['local_review_model'] == config.get('local_qwen_model'):
            raise ValueError('Configure a separate local review model')
        return 'local_review'
    if author == 'antigravity':
        return 'codex'
    return None
