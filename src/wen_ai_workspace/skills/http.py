"""HTTP adapters; callers must establish a current password session or company Key."""
import base64
from urllib.parse import quote

from starlette.responses import JSONResponse, Response

from . import packages


def version_number(value):
    if value in (None, ''):
        return None
    if not isinstance(value, str) or not value.isascii() or not value.isdigit() or not 1 <= int(value) <= 1000000:
        raise ValueError('无效的发布版本')
    return int(value)


def published_response(store, company, ident, version, operation='manifest', path=''):
    pub = store.published(company, ident, version)
    headers = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
               'Content-Security-Policy': "default-src 'none'; sandbox", 'Referrer-Policy': 'no-referrer'}
    if operation == 'manifest':
        base = '/client/skills/' + ident + '/versions/' + str(pub['version'])
        return JSONResponse(dict(pub['manifest'], files=[dict(f, url=base + '/files/' + quote(f['path'], safe='/'))
                            for f in pub['manifest']['files']], download_url=base + '/download'), headers=headers)
    if operation == 'download':
        headers['Content-Disposition'] = 'attachment; filename="' + pub['snapshot']['slug'] + '-v' + str(pub['version']) + '.zip"'
        return Response(packages.download(pub['snapshot']), media_type='application/zip', headers=headers)
    if operation == 'file':
        raw = packages.read_file(pub['snapshot']['files'], packages.file_path(path))
        if raw is None:
            raise ValueError('包内文件不存在')
        headers['Content-Disposition'] = "attachment; filename*=UTF-8''" + quote(path.split('/')[-1], safe='')
        return Response(raw, media_type='application/octet-stream', headers=headers)
    raise ValueError('读取接口不存在')


def web_api(web, request, company, user, action, body, post):
    store, owner, admin = web.skills, user['username'], user['role'] == 'owner'
    query = request.query_params
    if action == 'skills/catalog' and not post:
        return JSONResponse(store.listing(company, owner, query.get('scope', 'published'), admin,
                                         query.get('q', '')[:200], query.get('kind', ''), query.get('tag', '')[:30]))
    if action == 'skills/create' and post:
        return JSONResponse(store.create(company, owner, body))
    if action == 'skills/import' and post:
        value = dict(body)
        if body.get('format') == 'zip':
            encoded = body.get('data')
            if not isinstance(encoded, str) or len(encoded) > packages.MAX_ZIP * 4 // 3 + 4:
                raise ValueError('ZIP 不能超过10 MiB')
            try:
                raw = base64.b64decode(encoded, validate=True)
            except ValueError:
                raise ValueError('ZIP 编码无效') from None
            value['files'] = packages.import_zip(raw)
        elif body.get('format') == 'markdown':
            value['files'] = [{'path': 'SKILL.md' if body.get('kind') == 'skill' else 'WORKFLOW.md', 'text': body.get('text')}]
        else:
            raise ValueError('请选择 ZIP 或 Markdown 导入')
        return JSONResponse(store.create(company, owner, value))
    if action == 'skills/draft' and not post:
        return JSONResponse(store.draft(company, owner, query.get('id')))
    if action in ('skills/draft-file', 'skills/review-file') and not post:
        raw = store.file(company, owner, query.get('id'), query.get('path'), action == 'skills/review-file', admin)
        return Response(raw, media_type='application/octet-stream', headers={'Content-Disposition': "attachment; filename*=UTF-8''" + quote(query.get('path').split('/')[-1], safe=''), 'X-Content-Type-Options': 'nosniff'})
    if action == 'skills/delete' and post:
        result = store.delete_draft(company, owner, body.get('id'))
        web.store.audit(owner, 'skill_draft_deleted', True)
        return JSONResponse(result)
    if action == 'skills/repair-name' and post:
        return JSONResponse(store.repair_name(company, owner, body.get('id'), body.get('revision')))
    if action == 'skills/save' and post:
        return JSONResponse(store.save(company, owner, body.get('id'), body.get('revision'), body))
    if action == 'skills/submit' and post:
        result = store.submit(company, owner, body.get('id'), body.get('revision'))
        web.store.audit(owner, 'skill_submitted', True)
        return JSONResponse(result)
    if action == 'skills/review' and not post:
        return JSONResponse(store.review(company, query.get('id'), admin))
    if action == 'skills/decide' and post:
        result = store.decide(company, owner, body.get('id'), body.get('decision'), body.get('sha256'), body.get('note', ''), admin)
        web.store.audit(owner, 'skill_reviewed', True)
        return JSONResponse(result)
    if action == 'skills/retry' and post:
        return JSONResponse(store.retry(company, owner, body.get('publish_id'), admin))
    if action == 'skills/published' and not post:
        pub = store.published(company, query.get('id'), version_number(query.get('version')))
        from urllib.parse import urlencode
        files = packages.previews(pub['snapshot']['files'], lambda p: '/api/admin/skills/file?' + urlencode({'id': pub['id'], 'version': pub['version'], 'path': p, 'knowledge_path': company}))
        return JSONResponse(dict(pub['manifest'], files=files, versions=[r for r in store.releases(company, pub['id']) if r['status'] == 'pushed']))
    if action == 'skills/file' and not post:
        return published_response(store, company, query.get('id'), version_number(query.get('version')), 'file', query.get('path'))
    if action == 'skills/download' and not post:
        return published_response(store, company, query.get('id'), version_number(query.get('version')), 'download')
    if action == 'skills/clone' and post:
        return JSONResponse(store.clone(company, owner, body.get('id'), body.get('slug'), version_number(str(body['version'])) if body.get('version') else None))
    return JSONResponse({'error': '技能接口不存在或请求方法不支持'}, 404)
