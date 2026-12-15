"""
A local page for checking harvested rows against the video itself.

    python scripts/harvest/review.py          # then open http://127.0.0.1:8765
    python scripts/harvest/review.py --port 8766   # when another program already uses 8765

One row at a time: what the model read, the video embedded and cued to the second
it claims to have read it at, and Approve / Reject. Nothing is loaded into the
database by clicking; decisions go to harvest/decisions.jsonl and `load.py` reads
them. The video is embedded from YouTube rather than downloaded, so there is no
thumbnail extraction and no copy of anyone's video on this machine.

Order: rows the engine disagrees with most come first. That is where the model's
reading is most likely wrong *and* where the data is most worth having, so it is
where a person's attention buys the most. The gap is shown, never used to decide.

Keys: A approve, R reject, S skip, arrow keys move. The two numbers can be edited
before approving: the video is the authority, not the transcription.
"""
import http.server
import json
import os
import sys
import threading
import webbrowser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import harvest_lib as lib

PORT = 8765
_lock = threading.Lock()
_cat = None


def rows_payload(show_all=False):
    """By default only rows that could actually be loaded and are not already in the
    table: what a person's minutes should go to. `?all=1` shows the rest, with reasons."""
    global _cat
    _cat = _cat or lib.Catalogue()
    decisions = lib.load_decisions()
    have = lib.existing_keys()
    out, hidden = [], 0
    for item in lib.load_queue():
        r = item["row"]
        resolved, problems = lib.resolve(r, _cat)
        ok = lib.loadable(resolved, problems)
        dup = ok and lib.row_key(resolved) in have
        if not show_all and (not ok or dup) and item["id"] not in decisions:
            hidden += 1
            continue
        note = lib.annotate(resolved, r, _cat)
        out.append({**item, "resolved": resolved, "problems": problems, "engine": note,
                    "start": lib.parse_timestamp(r.get("timestamp")),
                    "in_table": dup, "hidden_count": hidden,
                    "decision": decisions.get(item["id"])})
    for x in out:
        x["hidden_count"] = hidden
    # Undecided first, then by the size of the engine's disagreement.
    out.sort(key=lambda x: (x["decision"] is not None,
                            -abs(x["engine"]["gap_pct"]) if x["engine"] else 0))
    return out


PAGE = r"""<!doctype html><meta charset=utf-8><title>PerfHub harvest review</title>
<style>
body{font:15px/1.45 system-ui;margin:0;background:#111;color:#ddd}
main{max-width:1180px;margin:0 auto;padding:16px;display:grid;grid-template-columns:3fr 2fr;gap:16px}
h1{font-size:15px;margin:0;padding:12px 16px;background:#000;color:#fa0;letter-spacing:.06em}
iframe,.novid{width:100%;aspect-ratio:16/9;border:0;background:#000;display:block}
.novid{display:grid;place-items:center}
table{width:100%;border-collapse:collapse}td{padding:3px 6px;border-bottom:1px solid #2a2a2a}
td:first-child{color:#888;width:42%}input{width:70px;background:#222;color:#fff;border:1px solid #444;padding:2px 4px}
button{font:inherit;padding:8px 18px;margin:8px 8px 0 0;border:0;border-radius:4px;cursor:pointer}
.ok{background:#2a7}.no{background:#c33}.sk{background:#444;color:#ddd}
.bad{color:#f66}.warn{color:#fb4}.good{color:#6c6}.small{font-size:12px;color:#888}
</style>
<h1>PERFHUB HARVEST REVIEW <span id=pos class=small></span></h1>
<main><div><div id=vid></div><p id=ev class=small></p></div><div id=side></div></main>
<script>
let rows=[],i=0;
const $=id=>document.getElementById(id), esc=s=>String(s??'—').replace(/[&<]/g,c=>({'&':'&amp;','<':'&lt;'}[c]));
const showAll=location.search.includes('all=1');
async function load(){rows=await (await fetch('/api/rows'+(showAll?'?all=1':''))).json();
  i=Math.max(0,rows.findIndex(r=>!r.decision));show()}
function show(){const x=rows[i];
  if(!x){$('side').innerHTML='<p>No rows. Run extract.py first.</p>';return}
  $('pos').textContent=` ${i+1}/${rows.length} · ${rows.filter(r=>r.decision).length} decided`+(x.hidden_count?` · ${x.hidden_count} hidden (cannot be loaded or already in the table; add ?all=1 to the address to see them)`:'');
  $('vid').innerHTML=`<div class=novid><button class=sk onclick=play()>Show video at ${esc(x.row.timestamp)}</button></div>`;
  $('ev').innerHTML=`<a style=color:#8af target=_blank href="${esc(x.url)}&t=${x.start}s">open on YouTube at ${esc(x.row.timestamp)}</a><br>
    caption: <b>${esc(x.row.caption_text)}</b><br>evidence: ${esc(x.row.evidence)}`;
  const r=x.row,e=x.engine,d=x.decision;
  const gap=e?`<span class="${Math.abs(e.gap_pct)>40?'warn':''}">engine ${e.engine_fps} fps (${e.gap_pct>0?'+':''}${e.gap_pct}%)${e.cpu_assumed?' · CPU assumed':''}</span>`:'<span class=small>engine: not comparable</span>';
  $('side').innerHTML=`<table>
   <tr><td>game<td>${esc(r.game)} → ${esc(x.resolved.game)}
   <tr><td>gpu<td>${esc(r.gpu)} → ${esc(x.resolved.gpu)}
   <tr><td>cpu / RAM<td>${esc(r.cpu)} / <span class="${(r.assumed||[]).includes('ram_gb')?'warn':''}">${esc(r.ram_gb)} GB</span>
   ${(r.assumed||[]).length?`<tr><td>assumed, not on screen<td class=warn>${esc(r.assumed.join(', '))}`:''}
   ${(x.resolved.derived||[]).length?`<tr><td>from the catalogue<td class=warn>${x.resolved.derived.map(esc).join('<br>')}`:''}
   <tr><td>resolution<td>${esc(r.resolution)} → ${esc(x.resolved.resolution)}
   <tr><td>preset<td>${esc(r.preset)} → ${esc(x.resolved.settings)}
   <tr><td>upscaling · FG · RT<td>${esc(x.resolved.upscaling)} · ${esc(x.resolved.frame_gen)} · ${esc(r.ray_tracing)}
   <tr><td>scene · fps source<td>${esc(r.scene)} · ${esc(r.fps_source)}
   <tr><td>average fps<td><input id=avg value="${r.avg_fps??''}">
   <tr><td>1% low<td><input id=low value="${r.low_1pct_fps??''}">
   <tr><td>engine<td>${gap}</table>
   ${x.problems.length?`<p class=bad>Cannot be loaded as is:<br>${x.problems.map(esc).join('<br>')}</p>`:'<p class=good>Maps cleanly onto the catalogue.</p>'}
   ${d?`<p class=small>Decided: <b>${esc(d.decision)}</b></p>`:''}
   <button class=ok onclick="decide('approve')">Approve (A)</button><button class=no onclick="decide('reject')">Reject (R)</button><button class=sk onclick="skip()">Skip (S)</button>`}
function play(){const x=rows[i];
  $('vid').innerHTML=`<iframe allow="autoplay;encrypted-media;fullscreen" src="https://www.youtube.com/embed/${x.video_id}?start=${x.start}&autoplay=1&rel=0"></iframe>`}
const skipped=new Set();
async function decide(kind){const x=rows[i];
  const n=v=>v===''?null:Number(v);
  await fetch('/api/decide',{method:'POST',body:JSON.stringify({id:x.id,decision:kind,
    override:{avg_fps:n($('avg').value),low_1pct_fps:n($('low').value)}})});
  x.decision={decision:kind};skipped.delete(x.id);next()}
function skip(){skipped.add(rows[i].id);next()}
// The next row nobody has decided on or skipped; when none is left, say so.
function next(){for(let k=1;k<=rows.length;k++){const j=(i+k)%rows.length;
    if(!rows[j].decision&&!skipped.has(rows[j].id)){i=j;return show()}}
  done()}
function done(){const c=k=>rows.filter(r=>r.decision&&r.decision.decision===k).length;
  const left=rows.filter(r=>!r.decision).length;
  $('vid').innerHTML='';$('ev').innerHTML='';$('pos').textContent=' done';
  $('side').innerHTML=`<h2>Nothing left to decide</h2>
   <p>${c('approve')} approved · ${c('reject')} rejected · ${left} skipped (not loaded)</p>
   ${left?'<button class=sk onclick="skipped.clear();i=-1;next()">Go through the skipped rows</button>':''}
   <p class=small>Close this tab and press Ctrl+C in the terminal, then tell Claude it is finished.</p>`}
function move(d){i=Math.min(rows.length-1,Math.max(0,i+d));show()}
addEventListener('keydown',e=>{if(e.target.tagName==='INPUT')return;
  ({a:()=>decide('approve'),r:()=>decide('reject'),s:skip,ArrowRight:()=>move(1),ArrowLeft:()=>move(-1)})[e.key]?.()});
load()
</script>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def _send(self, code, body, ctype):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path == "/":
            self._send(200, PAGE, "text/html; charset=utf-8")
        elif path == "/api/rows":
            self._send(200, json.dumps(rows_payload("all=1" in query)), "application/json")
        else:
            self._send(404, "not found", "text/plain")

    def do_POST(self):
        if self.path != "/api/decide":
            return self._send(404, "not found", "text/plain")
        d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        if d.get("decision") not in ("approve", "reject"):
            return self._send(400, "bad decision", "text/plain")
        with _lock:
            os.makedirs(lib.DATA, exist_ok=True)
            with open(lib.DECISIONS, "a", encoding="utf-8") as f:
                f.write(json.dumps({"id": d["id"], "decision": d["decision"],
                                    "override": d.get("override") or {}}) + "\n")
        self._send(200, "ok", "text/plain")

    def log_message(self, *a):
        pass


class _Server(http.server.ThreadingHTTPServer):
    # Windows lets a second process bind a port that is already in use when SO_REUSEADDR is set,
    # and then the other program answers the page. The review once lost a batch of approvals
    # that way, silently. Binding exclusively makes the clash an error instead.
    allow_reuse_address = False


def main():
    port = PORT
    if "--port" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1])
    try:
        server = _Server(("127.0.0.1", port), Handler)  # local only
    except OSError:
        sys.exit(f"  port {port} is already in use by another program, so decisions made on "
                 f"that page would not reach this tool.\n  Run: python scripts/harvest/review.py "
                 f"--port {port + 1}")
    url = f"http://127.0.0.1:{port}"
    print(f"  reviewing {len(lib.load_queue())} queued rows at {url}  (Ctrl+C to stop)")
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
