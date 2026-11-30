"""The GUI's page, for the app's own window only (its user agent carries the per-launch secret: window.py), its
assets, and the health check `decomp` asks to find a running app and its version.
"""

from __future__ import annotations

import html
import mimetypes
import secrets

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from ... import __version__, hostenv
from .. import edition, frontend_reload, window
from ..support import static_file
from . import App

# what the browser tab of 1.0.2 and older shows after updating into this version
OLD_PAGE = ("<!doctype html><meta charset=utf-8><title>decompdecomp</title>"
            "<body style='font:16px/1.5 system-ui;background:#0b0c0e;color:#e8e6e1;padding:3rem;max-width:46rem'>")
OLD_PAGE_LINUX = ("decompdecomp now opens in a window of its own (it just did, if it was updated): you can close this one. "
                  "Next time, use its app icon or run <code>decomp</code>.")
OLD_PAGE_WINDOWS = ("<p><b>This version of decompdecomp doesn't run on Windows.</b> Windows comes back in 1.0.4. Your projects "
                    "are safe, and update checks are now off, so 1.0.2 won't update itself again.</p>"
                    "<p>Go back to 1.0.2: in PowerShell, run</p><pre style='white-space:pre-wrap'>"
                    + hostenv.WSL_GO_BACK + "</pre><p>then start decompdecomp as before.</p>")


def register(app: App) -> None:
    mcp, secret, build_id, allowed_hosts = app.mcp, app.secret, app.build_id, app.allowed_hosts

    @mcp.custom_route("/", methods=["GET"])
    async def index(request: Request) -> Response:
        if request.headers.get("host") not in allowed_hosts:
            return JSONResponse({"error": "bad host"}, status_code=403)
        if app.web_login and not (app.web_login.authorized(request) or secrets.compare_digest(window.request_token(request), secret)):
            return RedirectResponse('/login', status_code=303, headers={'Cache-Control':'no-store'})
        if not app.web_login and not secrets.compare_digest(window.request_token(request), secret):
            return HTMLResponse(OLD_PAGE + (OLD_PAGE_WINDOWS if await app.call(hostenv.in_old_windows_install) else OLD_PAGE_LINUX), status_code=401)
        revisions = await app.call(frontend_reload.snapshot) if frontend_reload.enabled() else None
        page=(await app.call(static_file, "index.html")).decode()
        if revisions:
            page=page.replace('</head>', f'<meta name="decomp-live-reload" data-css="{revisions["css"]}" data-page="{revisions["page"]}"></head>')
            page=page.replace('</body>', '<script defer src="/assets/js/live-reload.js"></script></body>')
        if app.web_login and not secrets.compare_digest(window.request_token(request), secret):
            page=page.replace("form-action 'none'", "form-action 'self'").replace('<body>', '<body data-server-mode="1">')
            page=page.replace('</aside>', '<form class="web-session" method="post" action="/logout"><span>Server mode</span><button type="submit">Sign out</button></form></aside>', 1)
            page=page.replace('</head>', '<link rel="stylesheet" href="/assets/server.css"></head>')
        return HTMLResponse(page, headers={"Cache-Control": "no-store", 'Referrer-Policy':'same-origin', 'X-Frame-Options':'DENY'})

    @mcp.custom_route("/mc1-workbench", methods=["GET"])
    async def mc1_workbench(request: Request) -> Response:
        """Read-only MC1 triage and near-match workbench. No external assets, no state changes."""
        if request.headers.get("host") not in allowed_hosts:
            return JSONResponse({"error": "bad host"}, status_code=403)
        if app.web_login and not (app.web_login.authorized(request) or secrets.compare_digest(window.request_token(request), secret)):
            return RedirectResponse('/login', status_code=303, headers={'Cache-Control': 'no-store'})
        if not app.web_login and not secrets.compare_digest(window.request_token(request), secret):
            return HTMLResponse(OLD_PAGE + (OLD_PAGE_WINDOWS if await app.call(hostenv.in_old_windows_install) else OLD_PAGE_LINUX), status_code=401)
        slug = html.escape(request.query_params.get("slug", ""), quote=True)
        bucket = html.escape(request.query_params.get("bucket", "<=20"), quote=True)
        page = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>MC1 workbench</title>
<style>
body{font:14px/1.5 system-ui,sans-serif;background:#0b0c0e;color:#e8e6e1;margin:0;padding:1.5rem;max-width:92rem}
h1{font-size:1.4rem;margin:0 0 .5rem}.muted{color:#9aa0a6}.row{display:flex;gap:.5rem;align-items:center;flex-wrap:wrap;margin:.75rem 0}
button{font:inherit;padding:.35rem .7rem;border:1px solid #444;background:#181a1e;color:inherit;border-radius:6px;cursor:pointer}
button.on{background:#2d5b9a;border-color:#4b87d6}.err{color:#ff9a8a}table{border-collapse:collapse;width:100%;margin-top:.75rem}
th,td{border-bottom:1px solid #2a2d33;padding:.35rem .45rem;text-align:left;vertical-align:top}th{position:sticky;top:0;background:#14161a;z-index:1}
.small{font-size:.85rem}.tag{padding:.1rem .35rem;border:1px solid #444;border-radius:4px;margin-right:.2rem}
pre.diff{white-space:pre-wrap;word-break:break-word;background:#111318;padding:.6rem;border:1px solid #2a2d33;max-height:32rem;overflow:auto}
tr.fn{cursor:pointer}tr.fn:hover{background:#151922}
</style></head><body>
<h1>MC1 triage &amp; near-match workbench</h1>
<p class="muted small">Read-only. Classifications are evidence, not match status. Hand-written assembly never counts as genuine C.</p>
<div class="row"><label>Project <input id="slug" size="18"></label><span id="summary" class="muted"></span></div>
<div class="row" id="buckets"></div>
<div class="row"><label class="check"><input type="checkbox" id="onlyEligible"> Hide parked (3+ non-improving attempts)</label>
<label>Which diff <select id="diffWhich"><option value="latest">Latest</option><option value="best">Best</option><option value="matched">Matched</option></select></label></div>
<p id="error" class="err"></p>
<table id="rows"><thead><tr><th>Function</th><th>Triage</th><th>Confidence</th><th>Score</th><th>Insns</th><th>Attempts</th><th>Retry</th><th>Evidence</th><th>Flags</th><th>Source</th><th>Last attempt</th></tr></thead><tbody></tbody></table>
<details id="diffPanel"><summary>Instruction diff</summary><p id="diffMeta" class="muted small"></p><pre id="diffRows" class="diff">Select a function row.</pre></details>
<script>
const BUCKETS = ['<=20','21-100','>100','unbucketed'];
let bucket = '__BUCKET__';
function esc(v){return String(v ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function renderBuckets(){document.getElementById('buckets').innerHTML = BUCKETS.map(b=>`<button data-b="${b}" class="${b===bucket?'on':''}">${b}</button>`).join('');
  document.querySelectorAll('#buckets button').forEach(b=>b.onclick=()=>{bucket=b.dataset.b;const u=new URL(location.href);u.searchParams.set('bucket',bucket);history.replaceState(null,'',u);renderBuckets();load();});}
function renderSummary(d){const s=d.summary||{}, cats=s.categories||{}, bs=d.buckets||{};
  document.getElementById('summary').textContent = `${s.total||0} functions · open ${(s.statuses||{}).open||0} · asm ${(s.statuses||{}).asm||0} · `+
    Object.entries(cats).map(([k,v])=>`${k} ${v}`).join(', ')+` · buckets `+Object.entries(bs).map(([k,v])=>`${k} ${v}`).join(', ');}
function renderRows(d){const body=document.querySelector('#rows tbody');const only=document.getElementById('onlyEligible').checked;
  const rows=(d.queue||[]).filter(r=>!only||r.retry_state!=='stop');
  body.innerHTML=rows.map(r=>{
    const flags=Object.entries(r.meta_flags||{}).map(([k,v])=>v?`<span class="tag">${esc(k)}</span>`:'').join('');
    const last=r.last_attempt?`#${esc(r.last_attempt.id)} score ${esc(r.last_attempt.score)} via ${esc(r.last_attempt.via||'')}`:'';
    const retry=r.retry_state==='stop'?`<span class="tag">parked ${esc(r.non_improving_streak)}</span>`:'eligible';
    return `<tr class="fn" data-name="${esc(r.name)}"><td class="mono">${esc(r.name)}</td><td>${esc(r.category)}</td><td>${esc(r.confidence)}</td><td>${esc(r.score)}</td>`+
      `<td>${esc(r.n_insns)}</td><td>${esc(r.attempts)}</td><td>${retry}</td><td class="small">${esc(r.evidence)}</td><td>${flags}</td>`+
      `<td>${r.source_present?'yes':'no'}</td><td class="small">${last}</td></tr>`;}).join('')||'<tr><td colspan="11" class="muted">No functions in this bucket.</td></tr>';
  body.querySelectorAll('tr.fn').forEach(tr=>tr.onclick=()=>showDiff(tr.dataset.name));}
async function showDiff(name){const slug=document.getElementById('slug').value.trim();const which=document.getElementById('diffWhich').value;
  document.getElementById('diffMeta').textContent=`${name} · ${which} · loading…`;document.getElementById('diffRows').textContent='';
  try{const u=`/api/mc1-diff?slug=${encodeURIComponent(slug)}&name=${encodeURIComponent(name)}&which=${encodeURIComponent(which)}`;
    const d=await (await fetch(u,{credentials:'same-origin'})).json();if(d.error)throw new Error(d.error);
    document.getElementById('diffMeta').textContent=`${name} · ${which} · arch ${esc(d.arch||'?')} · ${d.detail?.kind||d.kind||''} · ${d.detail?.percent??''}%`;
    if(!d.supported){document.getElementById('diffRows').textContent=d.message||'Instruction diff unavailable.';return;}
    document.getElementById('diffRows').textContent=(d.rows||[]).map(r=>`${String(r[0]||' ')}  ${r[1]??''}   ${r[2]??''}`).join('\n')||'(no rows)';
  }catch(e){document.getElementById('diffMeta').textContent=`${name} · error`;document.getElementById('diffRows').textContent=String(e.message||e);}}
async function load(){document.getElementById('error').textContent='';const slug=document.getElementById('slug').value.trim();
  if(!slug){document.getElementById('error').textContent='Enter a project slug.';return;}
  try{const u=`/api/mc1-triage?slug=${encodeURIComponent(slug)}&bucket=${encodeURIComponent(bucket)}`;
    const d=await (await fetch(u,{credentials:'omit'})).json();if(d.error){throw new Error(d.error);}renderSummary(d);renderRows(d);}
  catch(e){document.getElementById('error').textContent=String(e.message||e);}}
document.getElementById('slug').value='__SLUG__';
document.getElementById('onlyEligible').onchange=()=>load();
renderBuckets();load();
</script></body></html>"""
        page = page.replace("__SLUG__", slug).replace("__BUCKET__", bucket)
        return HTMLResponse(page, headers={"Cache-Control": "no-store", 'Referrer-Policy': 'same-origin', 'X-Frame-Options': 'DENY'})

    @mcp.custom_route("/api/frontend-revision", methods=["GET"])
    async def frontend_revision(request: Request) -> Response:
        if (bad := app.guard(request)):
            return bad
        revisions = await app.call(frontend_reload.snapshot) if frontend_reload.enabled() else {}
        return JSONResponse({'enabled': frontend_reload.enabled(), **revisions}, headers={'Cache-Control': 'no-store'})

    @mcp.custom_route("/sw.js", methods=["GET"])
    async def service_worker(request: Request) -> Response:
        if request.headers.get('host') not in allowed_hosts:
            return Response(status_code=403)
        script = (await app.call(static_file, 'sw.js')).decode().replace('__BUILD__', build_id or __version__)
        return Response(script, media_type='text/javascript', headers={'Cache-Control':'no-cache', 'Service-Worker-Allowed':'/'})

    @mcp.custom_route("/assets/{name:path}", methods=["GET"])
    async def asset(request: Request) -> Response:
        if request.headers.get("host") not in allowed_hosts:
            return Response(status_code=403)
        name = request.path_params["name"]
        data = await app.call(static_file, name)
        if data is None:
            return Response(status_code=404)
        ctype = (await app.call(mimetypes.guess_type, name))[0] or "application/octet-stream"
        return Response(data, media_type=ctype, headers={"Cache-Control": "no-cache"})

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"ok": True, "app": "decomp-wtf", "edition": edition.NAME, "version": __version__,
                             "build": app.build_id, "mode":"serve" if app.headless else "desktop", "web_interface":app.web_login is not None})
