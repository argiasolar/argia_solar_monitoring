"""Look and building blocks of prologis.argia.com.mx (v292).

Co-branded: ARGIA's platform (clean white cards, ARGIA teal for every
action) dressed in Prologis's palette - the deep green of its wordmark
for the header and headings, and the four colours of its globe
(#1B4D4A deep green, #2CB5E5 sky, #23B2A9 teal, #71BE45 lime) as the
data colours. The Prologis logo is served from the server's brand folder
(never committed: the repo is public); without it the header shows the
word only.

Pure HTML/SVG helpers - no Flask here, so every piece is unit-testable.
"""
from __future__ import annotations

import html
import json
import math
from typing import Optional, Sequence, Tuple

DEEP, SKY, TEAL, LIME = "#1B4D4A", "#2CB5E5", "#23B2A9", "#71BE45"
ARGIA_TEAL, ARGIA_DEEP = "#05b1a9", "#053b38"
AMBER, RED, GREY = "#e8a23a", "#d0574f", "#9aa4ad"


def e(x) -> str:
    return html.escape("" if x is None else str(x), quote=True)


class T:
    """Bilingual text for one request: ``t('Sites', 'Sitios')``."""

    def __init__(self, lang: str = "en"):
        self.lang = "es" if lang == "es" else "en"

    def __call__(self, en: str, es: str) -> str:
        return es if self.lang == "es" else en


def num(v, d: int = 0) -> str:
    if v is None:
        return "-"
    return f"{v:,.{d}f}"


CSS = """
:root{--deep:#1B4D4A;--deep2:#123836;--sky:#2CB5E5;--teal:#23B2A9;--lime:#71BE45;--act:#05b1a9;--act2:#05847d;
--bg:#f3f5f4;--card:#fff;--ink:#14211f;--ink2:#3c4b49;--muted:#6b7a78;--line:#e2e7e6;--amber:#e8a23a;--red:#d0574f}
*{box-sizing:border-box}
html,body{margin:0;background:var(--bg);color:var(--ink);font:14.5px/1.55 "Segoe UI",Inter,Roboto,Helvetica,Arial,sans-serif;-webkit-font-smoothing:antialiased}
a{color:var(--act2);text-decoration:none}a:hover{color:var(--deep)}
.top{background:var(--deep);color:#fff;position:sticky;top:0;z-index:1100;box-shadow:0 2px 14px rgba(0,0,0,.18)}
.stripe{height:4px;background:linear-gradient(90deg,var(--deep2) 0 25%,var(--sky) 25% 50%,var(--teal) 50% 75%,var(--lime) 75% 100%)}
.topin{max-width:1920px;margin:0 auto;display:flex;align-items:center;gap:16px;padding:8px 24px}
.brand{display:flex;align-items:center;gap:12px;color:#fff;font-weight:800;letter-spacing:.02em;white-space:nowrap}
.brand img.pl{height:30px;background:#fff;border-radius:6px;padding:3px 8px}
.brand img.pl.rev{height:44px;background:none;border-radius:0;padding:0}
.brand .x{opacity:.6;font-weight:400}
.brand img.ar{height:22px;filter:brightness(0) invert(1)}
.brand .tag{font-size:11px;font-weight:600;letter-spacing:.16em;text-transform:uppercase;opacity:.75;border-left:1px solid rgba(255,255,255,.3);padding-left:12px}
nav.main{display:flex;gap:2px;margin-left:auto;flex-wrap:nowrap;flex:0 1 auto;min-width:0;overflow-x:auto;scrollbar-width:none}nav.main::-webkit-scrollbar{display:none}
nav.main a{color:#d7ebe8;padding:8px 11px;border-radius:9px;font-weight:600;font-size:13.5px;white-space:nowrap}
nav.main a:hover{background:rgba(255,255,255,.08);color:#fff}
nav.main a.on{background:#fff;color:var(--deep)}
@media(max-width:1500px){nav.main a{padding:7px 8px;font-size:13px}.who{font-size:12px}}
@media(max-width:1400px){nav.main a{padding:6px 7px;font-size:12.5px}.topin{gap:12px;padding:8px 16px}.brand{gap:9px}}
@media(max-width:1200px){.brand img.pl.rev{height:38px}.brand img.ar{height:19px}nav.main a{padding:6px 6px;font-size:12px}}
@media(max-width:1199px){nav.main{flex-wrap:wrap;overflow:visible;justify-content:flex-end}}
.who{display:flex;align-items:center;gap:10px;font-size:12.5px;color:#cfe3e0;white-space:nowrap;flex:none}
details.um{position:relative}details.um summary{cursor:pointer;list-style:none;color:#fff;font-weight:600;padding:6px 8px;border-radius:9px}details.um summary::-webkit-details-marker{display:none}details.um summary:hover,details.um[open] summary{background:rgba(255,255,255,.1)}details.um summary:after{content:' ▾';opacity:.7}details.um .menu{position:absolute;right:0;top:calc(100% + 6px);background:#fff;border-radius:12px;box-shadow:0 12px 30px rgba(0,0,0,.22);padding:6px;min-width:170px;z-index:1200}details.um .menu a{display:block;color:var(--deep);padding:8px 12px;border-radius:8px;font-weight:600}details.um .menu a:hover{background:#eef5f4}details.um .menu a.on{text-decoration:underline}
.who a{color:#fff;font-weight:600}.who a.on{text-decoration:underline}
.sample{background:repeating-linear-gradient(135deg,#fff7e6 0 14px,#fff1d6 14px 28px);color:#7a5200;text-align:center;font-size:12.5px;font-weight:700;padding:6px 12px;border-bottom:1px solid #f2dcae;letter-spacing:.02em}
main{max-width:1920px;margin:0 auto;padding:22px 24px 60px}
.hero{background:radial-gradient(1200px 300px at 85% -40%,rgba(44,181,229,.35),transparent 60%),linear-gradient(120deg,var(--deep2),var(--deep) 55%,#20605b);color:#fff;border-radius:20px;padding:26px 28px;position:relative;overflow:hidden}
.hero h1{font-size:30px;line-height:1.1;margin:4px 0 6px;font-weight:800;letter-spacing:-.01em}
.hero .k{font-size:11.5px;letter-spacing:.18em;text-transform:uppercase;color:#9fe3dc;font-weight:800}
.hero .sub{color:#cfe6e3;font-size:13.5px}
.hero .glow{position:absolute;right:-60px;bottom:-80px;width:320px;height:320px;border-radius:50%;background:conic-gradient(var(--deep) 0 25%,var(--sky) 0 50%,var(--teal) 0 75%,var(--lime) 0);opacity:.13}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-top:18px;position:relative}
.kpi{background:rgba(255,255,255,.09);border:1px solid rgba(255,255,255,.14);border-radius:14px;padding:12px 14px}
.kpi .l{font-size:11.5px;color:#bfe0dc;font-weight:700;letter-spacing:.04em}
.kpi .v{font-size:26px;font-weight:800;letter-spacing:-.01em;line-height:1.15}
.kpi .v small{font-size:13px;font-weight:600;color:#bfe0dc;margin-left:3px}
.kpi .d{font-size:11.5px;color:#a9cfca}
.live-dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--lime);box-shadow:0 0 0 0 rgba(113,190,69,.7);animation:pulse 1.8s infinite;margin-right:6px;vertical-align:1px}
@keyframes pulse{70%{box-shadow:0 0 0 9px rgba(113,190,69,0)}100%{box-shadow:0 0 0 0 rgba(113,190,69,0)}}
.grid{display:grid;gap:16px;margin-top:16px}
.g2{grid-template-columns:minmax(0,1.6fr) minmax(0,1fr)}.g3{grid-template-columns:repeat(3,minmax(0,1fr))}.g2e{grid-template-columns:repeat(2,minmax(0,1fr))}
@media(max-width:1520px){.brand .tag{display:none}}
@media(max-width:980px){.g2,.g3,.g2e{grid-template-columns:1fr}nav.main{margin-left:0;flex-wrap:wrap;overflow:visible}.topin{flex-wrap:wrap}}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px 18px;box-shadow:0 1px 2px rgba(20,33,31,.04)}
.card h2{font-size:15px;margin:0 0 10px;color:var(--deep);font-weight:800;display:flex;align-items:center;gap:8px}
.card h2 .r{margin-left:auto;font-size:12px;font-weight:600}
h1.pt{font-size:26px;color:var(--deep);margin:0 0 4px;font-weight:800;letter-spacing:-.01em}
.kick{font-size:11px;letter-spacing:.16em;text-transform:uppercase;color:var(--teal);font-weight:800}
.muted{color:var(--muted)}.small{font-size:12px}
table.t{width:100%;border-collapse:collapse;font-size:13.5px}
table.t th{text-align:left;font-size:11.5px;color:var(--muted);font-weight:700;letter-spacing:.03em;border-bottom:1px solid var(--line);padding:8px 8px;white-space:nowrap}
table.t td{border-bottom:1px solid var(--line);padding:9px 8px;vertical-align:middle}
table.t tr:hover td{background:#f8fbfa}
td.n,th.n,table.t th.n{text-align:right;font-variant-numeric:tabular-nums}
.pill{display:inline-block;border-radius:999px;padding:2px 10px;font-size:11.5px;font-weight:700;white-space:nowrap}
.s-ok{background:#e7f6ea;color:#2f7d32}.s-warn{background:#fff3df;color:#9a6100}.s-bad{background:#fde9e7;color:#b2443c}.s-off{background:#eef1f1;color:#5f6c6a}.s-info{background:#e5f5fc;color:#16759a}.s-lime{background:#eef8e6;color:#3f7a1f}
.btn{display:inline-flex;align-items:center;gap:6px;border:0;border-radius:10px;background:var(--act);color:#fff;font-weight:700;padding:9px 14px;font-size:13.5px;cursor:pointer;text-decoration:none}
.btn:hover{background:var(--act2);color:#fff}.btn.ghost{background:#fff;color:var(--deep);border:1px solid var(--line)}.btn.danger{background:var(--red)}
.btn.sm{padding:5px 10px;font-size:12px;border-radius:8px}
input,select,textarea{font:inherit;border:1px solid #cfd8d6;border-radius:10px;padding:8px 10px;background:#fff;color:var(--ink);width:100%}
textarea{min-height:90px}
label{font-size:12px;font-weight:700;color:var(--ink2);display:block;margin:10px 0 4px}
.form{max-width:640px}.row{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.flash{background:#e7f6ea;border:1px solid #bfe3c5;color:#245c28;border-radius:12px;padding:10px 14px;margin-bottom:14px}
.flash.err{background:#fde9e7;border-color:#f3c3be;color:#8a2f28}
.once{font-family:ui-monospace,Consolas,monospace;font-size:18px;background:#fffbe8;border:1px dashed #e8c75c;border-radius:10px;padding:10px 14px;display:inline-block;letter-spacing:.06em}
.tl{border-left:2px solid var(--line);margin-left:8px;padding-left:16px}.tl .ev{position:relative;margin-bottom:14px}
.tl .ev:before{content:"";position:absolute;left:-23px;top:5px;width:12px;height:12px;border-radius:50%;background:#fff;border:3px solid var(--teal)}
.chip{display:inline-flex;gap:6px;align-items:center;background:#f1f6f5;border:1px solid var(--line);border-radius:10px;padding:6px 10px;font-size:12.5px}
#map{height:620px;border-radius:16px;border:1px solid var(--line);position:relative;z-index:0;isolation:isolate}
.mini-map{height:460px!important}
@media(max-width:700px){.brand .tag{display:none}.kpis{grid-template-columns:1fr 1fr}.hero .glow{display:none}.hero h1{font-size:24px}
main{padding:14px 12px 40px}.hero{padding:20px 18px}.kpi .v{font-size:21px}table.t{font-size:12.5px}.pstep{display:none}.topin{padding:8px 12px;gap:10px}
.brand img.pl{height:24px}.brand img.pl.rev{height:34px}.brand img.ar{height:17px}nav.main a{padding:6px 9px;font-size:12.5px}.row{grid-template-columns:1fr}}
td.nw,th.nw{white-space:nowrap}
.hbar{height:9px;background:#e4ebea;border-radius:5px;overflow:hidden}.hbar i{display:block;height:100%;background:linear-gradient(90deg,var(--teal),var(--lime));border-radius:5px}
table.t.hot{table-layout:fixed;min-width:900px}form.hof{display:flex;gap:6px;align-items:center;flex-wrap:wrap}form.hof select{width:auto;padding:5px 8px}form.hof input[type=date]{width:auto;padding:4px 8px}form.hof input[type=text]{flex:1;min-width:160px;padding:5px 8px}
.shophero{background:radial-gradient(900px 260px at 90% -30%,rgba(113,190,69,.35),transparent 60%),linear-gradient(120deg,var(--deep2),var(--deep) 60%,#20605b);color:#fff;border-radius:20px;padding:24px 28px;display:flex;gap:16px;align-items:end;flex-wrap:wrap}
.shophero h1{font-size:26px;line-height:1.15;margin:4px 0 6px;font-weight:800}.shophero .sub{color:#cfe6e3;font-size:13.5px;max-width:760px}
.shophero .acts{margin-left:auto;display:flex;gap:8px;flex-wrap:wrap}.cartn{background:#fff;color:var(--act2);border-radius:999px;padding:0 8px;font-size:12px}
.tabs{display:flex;gap:6px;flex-wrap:wrap;margin:16px 0 4px}.tab{padding:7px 13px;border-radius:999px;background:#fff;border:1px solid var(--line);color:var(--ink2);font-weight:700;font-size:13px}
.tab.on{background:var(--deep);color:#fff;border-color:var(--deep)}.tab b{margin-left:4px;color:var(--teal)}
h2.cath{font-size:13px;letter-spacing:.14em;text-transform:uppercase;color:var(--teal);margin:22px 0 10px}
.shopgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(270px,1fr));gap:14px}
.svc{display:flex;flex-direction:column;background:#fff;border:1px solid var(--line);border-radius:16px;padding:16px 18px;color:var(--ink);transition:transform .12s,box-shadow .12s;position:relative;overflow:hidden}
.svc:before{content:"";position:absolute;left:0;top:0;right:0;height:4px;background:linear-gradient(90deg,var(--deep) 0 25%,var(--sky) 25% 50%,var(--teal) 50% 75%,var(--lime) 75%)}
.svc:hover{transform:translateY(-2px);box-shadow:0 10px 24px rgba(20,33,31,.10);color:var(--ink)}
.svc .cat{font-size:10.5px;letter-spacing:.14em;text-transform:uppercase;color:var(--muted);font-weight:800}
.svc h3{margin:4px 0 6px;font-size:16px;color:var(--deep)}.svc p{margin:0 0 8px;font-size:13px;color:var(--ink2)}
.svc ul,ul.inc{margin:0 0 10px;padding-left:18px;font-size:12.5px;color:var(--ink2)}
.svc .foot2{margin-top:auto;display:flex;flex-wrap:wrap;gap:6px 10px;align-items:center;border-top:1px solid var(--line);padding-top:10px}
.price{font-weight:800;color:var(--deep);font-size:16px}
.sitebox{max-height:300px;overflow:auto;border:1px solid var(--line);border-radius:12px;padding:4px 10px}
label.site,label.ck{display:flex;gap:8px;align-items:center;font-weight:400;margin:6px 0;font-size:13px;color:var(--ink)}
label.site input,label.ck input{width:auto}
.est{display:flex;gap:12px;align-items:center;justify-content:space-between;margin-top:14px;background:#f1f6f5;border-radius:12px;padding:12px 14px}
.est .big{font-size:22px;font-weight:800;color:var(--deep)}
table.t tr.lv-city td{background:#e9f3f1;border-top:2px solid #cfe2df}table.t tr.lv-park td{background:#f6faf9}table.t tr.sum td{background:var(--deep);color:#fff;font-weight:700;border-bottom:0}table.t tr.here td{background:#fdf7e3}.ptg{border:0;background:none;cursor:pointer;font:inherit;color:var(--muted);padding:0 6px 0 0;width:20px}.pnav{margin:0 0 12px}
.pcurve{position:relative;cursor:crosshair;touch-action:pan-y;user-select:none;-webkit-user-select:none}.pcurve svg{display:block}.pc-tip{position:absolute;top:4%;pointer-events:none;background:#14211f;color:#fff;border-radius:10px;padding:8px 14px;min-width:96px;white-space:nowrap}.pc-tip[hidden]{display:none}
.pc-t,.pc-n{font-size:12.5px}.pc-v{font-size:20px;font-weight:700;line-height:1.3}.pc-x{display:flex;justify-content:space-between;gap:16px;font-size:12.5px;margin-top:3px}
button.kpi{font:inherit;color:inherit;text-align:left;cursor:pointer;display:flex;flex-direction:column;justify-content:flex-start;width:100%}button.kpi:hover{background:rgba(255,255,255,.16)}button.kpi[aria-expanded=true]{background:#fff;border-color:#fff}button.kpi[aria-expanded=true] .v{color:var(--deep)}button.kpi[aria-expanded=true] .l,button.kpi[aria-expanded=true] .d,button.kpi[aria-expanded=true] .v small{color:#4b625e}
.kpx{position:relative;min-height:44px;margin-top:14px;font-size:14.5px}.kpx>div{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px 24px}.kpx>div[hidden]{display:none}.kpx .btn{background:#fff;color:var(--deep)}
.svl{display:flex;align-items:center;gap:10px;min-height:34px}.svl b{font-size:16px;color:var(--deep)}.svn{margin-top:12px;border-radius:10px;padding:10px 14px;background:#eef4f2;font-size:13px}.svn.bad{background:#fbebcb}
.rgs{display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center;margin:0 0 10px;font-size:12.5px}.rgs>div,.rgs form{display:flex;flex-wrap:wrap;gap:4px;align-items:center}.rgs a.rg,.rgs span.rg{padding:5px 10px;border-radius:8px;border:1px solid var(--line);font-weight:600;color:var(--act2);text-decoration:none;white-space:nowrap}.rgs a.rg:hover{background:#eef4f2}.rgs a.rg[aria-current]{background:var(--deep);border-color:var(--deep);color:#fff}.rgs span.rg{color:#9aa7a5;border-style:dashed;cursor:not-allowed}.rgs input{width:auto;margin:0;padding:4px 6px;font-size:12.5px;min-height:0}.rgs .k{color:var(--muted);margin-right:4px}#power[aria-busy=true]{opacity:.55}@media(max-width:700px){.rgs a.rg,.rgs span.rg{padding:9px 11px}}
.psum{display:flex;flex-wrap:wrap;gap:2px 18px;align-items:baseline;margin:0 0 8px;font-size:13px}.psum b{font-size:18px;color:var(--deep)}.pkey{display:inline-block;width:22px;border-top:2px dashed var(--deep);opacity:.7;vertical-align:middle;margin-right:6px}
.wrow{display:flex;flex-wrap:wrap;gap:16px;align-items:flex-start;margin-top:16px}.wrow>.card{flex:1 1 410px;min-width:0;margin:0;overflow-x:auto}.wrow>#weather{flex:999 1 640px}
table.wtree th[scope=row]{font-size:inherit;font-weight:400;letter-spacing:0;color:var(--ink);white-space:normal;padding-top:2px;padding-bottom:2px}table.wtree tr[data-p]:hover>*{background:#f6faf9}table.wtree td{vertical-align:middle}table.wtree th[scope=row]{min-width:236px}table.wtree td,table.wtree th.n{padding-left:5px;padding-right:5px}.wtree .wsite{padding-left:48px}
.wtg{display:flex;align-items:center;gap:10px;min-height:44px;width:100%;border:0;background:none;padding:0;font:inherit;font-weight:700;color:var(--ink);text-align:left;cursor:pointer}.wtg.w-park{padding-left:24px;font-weight:600}
.wmark{width:14px;flex:none;color:var(--act2)}.wcount{font-weight:400;font-size:12px;color:var(--muted);padding-left:10px}.wsite{display:flex;align-items:center;gap:10px;min-height:44px;padding-left:62px}.wsite a{font-weight:600}
.wdot{flex:none;width:10px;height:10px;border-radius:50%}.wsub{display:block;font-size:12px;color:var(--muted)}table.t td.wpend{color:#875000}.wbad{color:#b3261e}
table.tot{max-width:340px;margin:10px 0 0 auto}table.tot td{border:0;padding:3px 8px}
form.qf{display:flex;gap:6px;justify-content:flex-end}form.qf input{width:110px;padding:4px 8px}
.stepper{display:flex;gap:4px;margin:10px 0 4px;flex-wrap:wrap}.stepper .st{flex:1;min-width:90px;font-size:11.5px;font-weight:700;color:var(--muted)}
.stepper .st i{display:block;height:8px;border-radius:4px;background:#e4ebea;margin-bottom:4px}.stepper .st.done i{background:var(--teal)}.stepper .st.now i{background:var(--lime)}.stepper .st.now{color:var(--deep)}
.facts{display:grid;grid-template-columns:1fr 1fr;gap:10px}
th.grp{background:#f1f6f5;color:var(--deep)!important;font-size:12px!important;letter-spacing:.12em!important;text-transform:uppercase}
.foot{max-width:1920px;margin:0 auto;padding:0 24px 30px;color:var(--muted);font-size:11.5px;display:flex;gap:14px;flex-wrap:wrap}
.plegend{margin-top:12px;border-top:1px solid var(--line);padding-top:6px}
.plegend .lgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:0 22px}
.plegend .lgh{display:flex;align-items:baseline;gap:10px;font-weight:800;font-size:12.5px;margin:10px 0 2px;letter-spacing:.02em;border-bottom:1px dashed var(--line);padding-bottom:3px}
.plegend .lrow{display:flex;align-items:flex-start;gap:8px;margin:0;padding:4px 0;font-weight:400;font-size:13px;color:var(--ink);cursor:default}
.plegend.sel .lrow{cursor:pointer}.plegend .lrow input{width:auto;margin:3px 0 0}
.plegend .ldot{flex:none;width:12px;height:12px;border-radius:50%;margin-top:4px;box-shadow:0 0 0 2px #fff,0 0 0 3px var(--line)}
.plegend .lsub{display:block;font-size:11.5px;color:var(--muted)}.plegend a{color:var(--ink)}.plegend a:hover{color:var(--act2)}
.hero.tiles{padding:6px 18px 18px}
.legend span{display:inline-flex;align-items:center;gap:6px;margin-right:14px;font-size:12px}.legend i{width:10px;height:10px;border-radius:50%;display:inline-block}
.login{min-height:100vh;display:grid;grid-template-columns:1.1fr 1fr}
.login .art{background:radial-gradient(800px 400px at 20% 120%,rgba(113,190,69,.35),transparent 60%),radial-gradient(700px 400px at 100% -10%,rgba(44,181,229,.35),transparent 60%),linear-gradient(140deg,#0f2f2d,var(--deep));color:#fff;padding:48px;display:flex;flex-direction:column;justify-content:space-between}
.login .art h1{font-size:40px;line-height:1.05;margin:0 0 12px;font-weight:800;letter-spacing:-.02em}
.login .box{display:flex;align-items:center;justify-content:center;padding:40px;background:#fff}
.login .box form{width:100%;max-width:380px}
@media(max-width:900px){.login{grid-template-columns:1fr}.login .art{padding:28px;min-height:auto}}
.clogo{display:inline-flex;align-items:center;justify-content:center;width:44px;height:30px;border-radius:7px;background:#fff;border:1px solid var(--line);overflow:hidden;flex:none;vertical-align:middle}
.clogo img{max-width:40px;max-height:26px;object-fit:contain}.clogo.mono{color:#fff;font-weight:800;font-size:12px;letter-spacing:.04em;border:0}
.clogo.mid{width:100px;height:46px;border-radius:9px}.clogo.mid img{max-width:92px;max-height:40px}.clogo.mid.mono{font-size:15px;width:46px}.clogo.big{width:120px;height:64px;border-radius:12px}.clogo.big img{max-width:108px;max-height:54px}.clogo.big.mono{font-size:22px}
.lcount{background:rgba(113,190,69,.16);border-color:rgba(113,190,69,.45)}.lcount .v{font-variant-numeric:tabular-nums}
.lscroll{position:relative}.lgrid2{display:grid;grid-auto-flow:column;grid-template-rows:repeat(2,auto);grid-auto-columns:150px;gap:10px;overflow-x:auto;scroll-snap-type:x proximity;scroll-padding:0 4px;padding:2px 2px 10px;scrollbar-width:thin;overscroll-behavior-x:contain}.lgrid2>.ltile{scroll-snap-align:start}.lsb{position:absolute;top:calc(50% - 22px);z-index:2;width:36px;height:36px;border-radius:50%;border:1px solid var(--line);background:#fff;box-shadow:0 4px 12px rgba(20,33,31,.15);font-size:22px;line-height:1;color:var(--ink);cursor:pointer;transition:opacity .15s}.lsb[data-d="-1"]{left:-12px}.lsb[data-d="1"]{right:-12px}.lsb:disabled{opacity:0;pointer-events:none}@media(max-width:640px){.lsb{display:none}.lgrid2{grid-auto-columns:138px}.lwall{grid-auto-columns:116px}}
.ltile{display:flex;flex-direction:column;align-items:flex-start;gap:4px;border:1px solid var(--line);border-radius:12px;padding:10px;color:var(--ink)}
.ltile:hover{box-shadow:0 6px 16px rgba(20,33,31,.08);color:var(--ink)}.ltile span{font-weight:700;font-size:13px;line-height:1.2}.ltile small{color:var(--muted);font-size:11.5px}
.ccard .clogo{margin-bottom:8px}.lhead{display:flex;gap:16px;align-items:center;margin:4px 0 6px}
.satimg{display:block;width:100%;aspect-ratio:16/9;object-fit:cover;border-radius:12px;background:#dfe6e4}.satwrap{position:relative}.satpin{position:absolute;left:50%;top:50%;width:34px;height:46px;transform:translate(-50%,-100%);pointer-events:none;filter:drop-shadow(0 3px 4px rgba(0,0,0,.45))}
form.lfilt{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:10px 0}form.lfilt input{flex:1;min-width:220px;width:auto}form.lfilt select{width:auto;max-width:220px}
.grid.lg>*{min-width:0}.clogo.plain{border:0;background:none;border-radius:0}.lwall{display:grid;grid-auto-flow:column;grid-template-rows:repeat(2,64px);grid-auto-columns:132px;gap:10px;margin:10px 0 6px;overflow-x:auto;scroll-snap-type:x proximity;padding:2px 2px 10px;scrollbar-width:thin;overscroll-behavior-x:contain}.lwall>a{scroll-snap-align:start}.lwall a[hidden],.ccard[hidden]{display:none!important}.csearch{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin:6px 0 4px}.csearch input{flex:1;min-width:220px;max-width:420px}.lwall a{display:flex;align-items:center;justify-content:center;height:64px;padding:8px;background:#fff;border:1px solid var(--line);border-radius:10px}.lwall img{max-width:100%;max-height:46px;object-fit:contain}.ltile,.ccard{align-items:center!important;text-align:center}.ccard .foot2{justify-content:center}.ltile .clogo,.ccard .clogo{margin:0 auto 6px}.chpane[hidden]{display:none}.docgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:10px}.docf{display:flex;align-items:center;gap:10px;border:1px solid var(--line);border-radius:10px;padding:8px 10px;color:var(--ink);background:#fff;min-width:0}.docf:hover{box-shadow:0 4px 12px rgba(20,33,31,.08)}.docf>span:nth-child(2){flex:1;min-width:0}.docf b{display:block;font-size:13px}.docf small{display:block;color:var(--muted);font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.docic{font-size:22px}.docdl{font-size:15px;padding:4px 8px;border-radius:8px;border:1px solid var(--line);cursor:pointer}.docdl:hover{background:#f3f6f5}.calgrid{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:4px}.calh{font-size:11px;font-weight:700;color:var(--muted);text-transform:uppercase;padding:2px 4px}.cald{min-height:92px;border:1px solid var(--line);border-radius:8px;padding:4px;background:#fff;min-width:0;overflow:hidden}.cald.out{background:#f6f8f7;opacity:.6}.cald.today{border-color:var(--teal);box-shadow:inset 0 0 0 1px var(--teal)}.calnum{font-size:11px;font-weight:700;color:var(--muted)}.calev{display:block;font-size:11px;line-height:1.25;border-left:3px solid;padding:2px 4px;margin-top:3px;background:#f3f6f5;border-radius:4px;color:var(--ink);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.calev span{display:block;color:var(--muted);font-size:10px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}@media(max-width:700px){.cald{min-height:64px}.calev span{display:none}.calh{font-size:9px}}th.srt{cursor:pointer;user-select:none;white-space:nowrap}th.srt::after{content:" ↕";opacity:.3;font-size:.85em}th.srt[aria-sort=ascending]::after{content:" ▲";opacity:.8}th.srt[aria-sort=descending]::after{content:" ▼";opacity:.8}.sitebox>div{overflow:visible!important}.sitebox table.t tr:first-child th{position:sticky;top:-4px;background:#fff;z-index:1}button.tab{cursor:pointer;font:inherit}.lchips{display:flex;gap:8px;flex-wrap:wrap;margin:6px 0 14px}.lbtns{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px}.phead{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:24px;align-items:center;padding:18px 22px;margin:6px 0 14px}.phlogo{width:136px;height:78px;border:1px solid var(--line);border-radius:12px;background:#fff;display:flex;align-items:center;justify-content:center;overflow:hidden}.phlogo .clogo{margin:0}.phlogo .clogo.big.plain{width:120px;height:64px}.phlogo .clogo.big.mono{width:64px;height:64px;border-radius:12px}.phmain{min-width:0}.phmain .kick{margin:0 0 4px}.phmain h1{margin:0;font-size:28px;line-height:1.15;font-weight:800;letter-spacing:-.01em;color:var(--ink)}.phfacts{display:flex;flex-wrap:wrap;align-items:center;gap:6px 22px;margin-top:10px;font-size:12.5px;color:var(--muted)}.phfacts span:not(.pill){display:inline-flex;align-items:baseline;gap:6px}.phfacts b{color:var(--ink);font-weight:700;font-size:13.5px}.phact{display:flex;flex-direction:column;gap:8px;align-items:stretch}.phact:empty{display:none}.phact .btn{justify-content:center;white-space:nowrap}@media(max-width:760px){.phead{grid-template-columns:1fr;gap:14px}.phlogo{width:112px;height:64px}.phlogo .clogo.big.plain{width:100px;height:54px}.phact{flex-direction:row;flex-wrap:wrap}}.ledpill{background:#71BE4526;color:#2f6b12;font-weight:700;white-space:nowrap;margin-left:4px}.ledpill:hover{background:#71BE4544;color:#1f4d0a}.pmap{height:440px;border-radius:12px;background:#dfe6e4;z-index:0}.pmap.pinning{cursor:crosshair}.lpinwrap{background:none;border:0}.lpin{width:34px;height:46px;display:block;filter:drop-shadow(0 3px 4px rgba(0,0,0,.45))}.pinbar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:8px}.pinbar [hidden]{display:none!important}.lbtns:empty{display:none}.offgrid{display:grid;grid-template-columns:minmax(260px,340px) minmax(0,1fr);gap:16px;align-items:start;margin-top:10px}.offform{position:sticky;top:76px;max-width:none}.offform label{margin-top:10px}.inp{display:flex;align-items:center;gap:8px}.inp input{max-width:150px}.dealbar{position:relative;height:16px;border-radius:8px;background:#eef2f1;margin:10px 0 4px}.dealbar .zone{position:absolute;top:0;bottom:0;border-radius:8px;background:#71BE4566;border:1px solid #71BE45}.dealbar .zone.bad{background:#d0574f33;border-color:#d0574f}.dealbar .mark{position:absolute;top:-5px;width:4px;height:26px;margin-left:-2px;background:var(--deep);border-radius:2px}.dealaxis{display:flex;justify-content:space-between;font-size:11.5px;color:var(--muted)}.suggs{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:10px}.sugg{border:1px solid var(--line);border-radius:12px;padding:10px 12px;display:flex;flex-direction:column;gap:6px}.sugg .btn{align-self:flex-start}@media(max-width:900px){.offgrid{grid-template-columns:1fr}.offform{position:static}}
"""


def stripe_svg(size: int = 22) -> str:
    """A small four-colour disc - ARGIA's nod to the Prologis globe, drawn,
    not copied (the real logo comes from the server's brand folder)."""
    r = size / 2
    parts = []
    cols = [DEEP, SKY, TEAL, LIME]
    for i, c in enumerate(cols):
        a0, a1 = i * math.pi / 2 - math.pi / 2, (i + 1) * math.pi / 2 - math.pi / 2
        x0, y0 = r + r * math.cos(a0), r + r * math.sin(a0)
        x1, y1 = r + r * math.cos(a1), r + r * math.sin(a1)
        parts.append(f'<path d="M{r},{r} L{x0:.2f},{y0:.2f} A{r},{r} 0 0 1 {x1:.2f},{y1:.2f} Z" fill="{c}"/>')
    return f'<svg width="{size}" height="{size}" viewBox="0 0 {size} {size}" aria-hidden="true">{"".join(parts)}</svg>'


def status_pill(status: str, t: T) -> str:
    m = {"producing": ("s-ok", t("Producing", "Produciendo")),
         "night": ("s-off", t("Night", "Noche")),
         "inverter_fault": ("s-bad", t("Inverter fault", "Falla de inversor")),
         "comm_loss": ("s-warn", t("Communication loss", "Sin comunicación")),
         # v427: measured plants
         "not_producing": ("s-bad", t("Not producing", "Sin producir")),
         "limited": ("s-off", t("Nothing to feed", "Sin consumo")),
         "review": ("s-warn", t("ARGIA is checking", "ARGIA revisando")),
         "no_data": ("s-off", t("No data", "Sin datos")),
         "not_connected": ("s-off", t("Not connected yet", "Aún sin conexión")),
         "pre_pto": ("s-info", t("Before PTO", "Antes de PTO"))}
    cls, txt = m.get(status, ("s-off", status))
    return f'<span class="pill {cls}">{e(txt)}</span>'


# ------------------------------------------------------------------ charts
# v434: the tiles answer a click with their explanation. The page reloads itself, so the choice is kept in this tab.
KPI_JS = """<script>(function(){var T=[].slice.call(document.querySelectorAll('button.kpi')),K='pl_kpi';if(!T.length)return;
function pick(n){T.forEach(function(b,i){b.setAttribute('aria-expanded',i===n?'true':'false');document.getElementById(b.getAttribute('aria-controls')).hidden=i!==n;});}
var n=1;try{n=+(sessionStorage.getItem(K)||1);}catch(e){}pick(T[n]?n:1);
T.forEach(function(b,i){b.addEventListener('click',function(){pick(i);try{sessionStorage.setItem(K,i);}catch(e){}});});})();</script>"""

# v440: a state of The plants now filters Line by line. Plants of other states and the places left empty are hidden, the places
# that stay show no sums (theirs cover every plant) and the summary row is the one of the state. Kept in this tab across reloads.
STATE_JS = """<style>#lines{scroll-margin-top:70px}button.stf{font:inherit;color:inherit;display:flex;width:100%;min-height:44px;align-items:center;justify-content:space-between;gap:12px;padding:6px 12px;margin-top:6px;background:none;border:1px solid var(--line);border-radius:10px;cursor:pointer;text-align:left}
button.stf:hover{border-color:var(--teal)}button.stf[aria-pressed=true]{border-color:var(--teal);box-shadow:inset 0 0 0 1px var(--teal)}
.ptf{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:4px 0 10px}.ptf[hidden],#ptall[hidden],.flt .off{display:none!important}
.flt tr[data-p]:not([data-s]):not(.off){display:table-row!important}.flt tr[data-s]:not(.off){display:table-row!important}.flt tr[data-p]:not([data-s])>td:nth-child(n+2){color:transparent;user-select:none}.flt tr[data-p]:not([data-s])>td:nth-child(n+2)>*{visibility:hidden}.flt .ptg{display:none}</style>
<script>(function(){var T=document.getElementById('ptree'),N=document.getElementById('ptf'),A=document.getElementById('ptall'),K='pl_state';if(!T||!N)return;
var B=[].slice.call(document.querySelectorAll('button.stf')),R=[].slice.call(T.querySelectorAll('tr[data-p]')),sums=[].slice.call(T.querySelectorAll('tr.sum')),cur='';
function show(k){var b=B.filter(function(x){return x.dataset.s===k;})[0];cur=b?k:'';B.forEach(function(x){x.setAttribute('aria-pressed',x===b?'true':'false');});
var hit=R.filter(function(r){return r.dataset.s===cur;}).map(function(r){return r.dataset.p;});
R.forEach(function(r){var on=!cur||(r.dataset.s?r.dataset.s===cur:hit.some(function(p){return p.indexOf(r.dataset.p+'/')===0;}));r.classList.toggle('off',!on);});
sums.forEach(function(r){r.hidden=(r.dataset.t||'')!==cur;});T.classList.toggle('flt',!!cur);if(A)A.hidden=!!cur;N.hidden=!cur;
if(cur)N.firstChild.textContent=b.querySelector('.pill').textContent+': '+hit.length+' '+N.dataset.of+' '+N.dataset.n+' '+N.dataset.w;}
function pick(k){show(k);try{sessionStorage.setItem(K,cur);}catch(e){}}
B.forEach(function(b){b.addEventListener('click',function(){pick(b.dataset.s===cur?'':b.dataset.s);
var c=document.getElementById('lines');if(cur&&c.getBoundingClientRect().top>innerHeight-160)c.scrollIntoView({block:'start'});});});
N.querySelector('button').addEventListener('click',function(){var b=B.filter(function(x){return x.dataset.s===cur;})[0];pick('');if(b)b.focus({preventScroll:true});});
var k='';try{k=sessionStorage.getItem(K)||'';}catch(e){}if(k)show(k);})();</script>"""

# v436: the pins of the portfolio map. Cities are rings (a slice per state, the number of plants inside), a city opens into its
# parks and a park into its plants, spread around their place so that none hides another. Near enough to see the roofs
# (zoom NEAR) every plant stands at its own coordinates. Needs in scope: m (map), P (points), LB (words), pop, esc.
PIN_CSS = """<style>.pin{display:block;position:relative;width:44px;height:44px;font-family:inherit;color:#14211f;cursor:pointer}
.pin .rg{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);border-radius:50%;display:flex;align-items:center;justify-content:center;box-shadow:0 0 0 2px #fff,0 1px 5px rgba(20,33,31,.45)}
.pin .rg i{border-radius:50%;background:#fff;font:700 15px/1 inherit;font-style:normal;font-weight:700;font-size:15px;display:flex;align-items:center;justify-content:center}
.pin .lb{position:absolute;background:#fff;border-radius:6px;padding:2px 7px;white-space:nowrap;line-height:1.3;font-size:13px;box-shadow:0 1px 4px rgba(20,33,31,.25)}.pin .lb b{display:block;font-size:14px}
.pin .R{left:50px;top:3px}.pin .L{right:50px;top:3px;text-align:right}.pin .U{left:50%;top:44px;transform:translateX(-50%);text-align:center}
.pinm:hover,.pinm:focus{z-index:10000!important}.pinm:hover .rg,.pinm:focus .rg{box-shadow:0 0 0 3px #14211f}.pinm:focus{outline:0}
.mcr{background:#fff;border-radius:10px;padding:3px;display:flex;flex-wrap:wrap;align-items:center;box-shadow:0 1px 5px rgba(20,33,31,.35)}.mcr button{border:0;background:none;font:700 13px/1.2 inherit;font-weight:700;font-size:13px;color:#05706a;border-radius:8px;min-height:34px;padding:0 9px;cursor:pointer}
.mcr button[aria-current]{background:#ddebe8;color:#1b4d4a}.mcr span{font-size:12px;color:#55655f;padding:0 8px}@media print{.mcr{display:none}}</style>"""
PIN_JS = """var HID={},NEAR=14,AT={c:null,k:null},LY=L.layerGroup().addTo(m),BAR=L.control({position:'bottomleft'});
BAR.onAdd=function(){var d=L.DomUtil.create('div','mcr');L.DomEvent.disableClickPropagation(d);return d;};BAR.addTo(m);
function vis(){return P.filter(function(p){return !HID[p.code];});}
function uniq(l,k){var o=[];l.forEach(function(p){if(o.indexOf(p[k])<0)o.push(p[k]);});return o;}
function mid(l){var a=0,b=0;l.forEach(function(p){a+=p.lat;b+=p.lon;});return L.latLng(a/l.length,b/l.length);}
function note(l){var n=l.filter(function(p){return LB.bad.indexOf(p.st)>=0;}).length;return n?n+' '+(n>1?LB.badn:LB.bad1):LB.bad0||l.length+' '+(l.length>1?LB.siten:LB.site1);}
function pie(l){var d=0,s=l.slice().sort(function(a,b){return a.rk-b.rk;}),o=[],i=0,j;while(i<s.length){j=i;while(j<s.length&&s[j].c===s[i].c)j++;
o.push(s[i].c+' '+(d/s.length*360).toFixed(1)+'deg '+(j/s.length*360).toFixed(1)+'deg');d=j;i=j;}return 'conic-gradient('+o.join(',')+')';}
function pin(at,name,sub,n,bg,side,go,z){var w=n?Math.round(36+Math.min(n,26)*.55):26;
var k=L.marker(at,{keyboard:true,riseOnHover:true,zIndexOffset:z||0,icon:L.divIcon({className:'pinm',iconSize:[44,44],iconAnchor:[22,22],popupAnchor:[0,-14],
html:'<span class="pin"><span class="rg" style="width:'+w+'px;height:'+w+'px;background:'+bg+'">'+(n?'<i style="width:'+(w-14)+'px;height:'+(w-14)+'px">'+n+'</i>':'')+'</span>'+(side?'<span class="lb '+side+'"><b>'+esc(name)+'</b>'+esc(sub)+'</span>':'')+'</span>'})}).addTo(LY);
var e=k.getElement();if(e){e.setAttribute('role','button');e.setAttribute('aria-label',(n?n+' ':'')+name+', '+sub);}if(go)k.on('click',go);return k;}
function site(p,at,side){var w=LB.st[p.st]||LB.prj;return pin(at,p.name,w.charAt(0).toUpperCase()+w.slice(1),0,p.c,side,null,-p.rk).bindPopup(pop(p),{minWidth:240,maxWidth:280});}
function ring(l,o,i,n){var s=m.getSize(),a=-Math.PI/2+(n===2?Math.PI/2:0)+i*2*Math.PI/n,f=n>9&&i%2?.58:1,z=m.getZoom();if(n===1)return o;
return m.unproject(m.project(o,z).add([Math.min(270,s.x*(n<4?.24:.33))*f*Math.cos(a),Math.min(205,s.y*(n<4?.22:.31))*f*Math.sin(a)-10]),z);}
function lead(a,b){L.polyline([a,b],{color:'#1b4d4a',weight:1.5,dashArray:'3 4',interactive:false}).addTo(LY);}
function open(c,k){var l=vis().filter(function(p){return p.ct===c&&(!k||p.pk===k);});if(!l.length)return top();
var ks=uniq(l,'pk');AT={c:c,k:k||(ks.length===1?ks[0]:null)};var z=AT.k?11:10;m.closePopup();m.setView(mid(l),z,{animate:false});draw();}
function top(){AT={c:null,k:null};m.closePopup();fitAll();draw();}
function draw(){LY.clearLayers();var v=vis(),z=m.getZoom(),l,o;
if(AT.c){l=v.filter(function(p){return p.ct===AT.c&&(!AT.k||p.pk===AT.k);});if(!l.length)AT={c:null,k:null};}
if(z>=NEAR){v.forEach(function(p){site(p,[p.lat,p.lon],'U');});}
else if(!AT.c){var cs=uniq(v,'ct').map(function(c){var q=v.filter(function(p){return p.ct===c;});return {c:c,l:q,at:m.project(mid(q),z)};});
for(var t=0;t<12;t++)cs.forEach(function(a,i){cs.forEach(function(b,j){if(j<=i)return;var d=b.at.subtract(a.at),r=Math.sqrt(d.x*d.x+d.y*d.y)||1,g=(54-r)/2;if(g>0){var u=L.point(d.x/r||1,d.y/r);a.at=a.at.subtract(u.multiplyBy(g));b.at=b.at.add(u.multiplyBy(g));}});});
cs.forEach(function(a){var left=cs.some(function(b){return b!==a&&b.at.x>=a.at.x&&b.at.x-a.at.x<200&&Math.abs(b.at.y-a.at.y)<60;});
pin(m.unproject(a.at,z),a.c,note(a.l),a.l.length,pie(a.l),left?'L':'R',function(){open(a.c);});});}
else{o=mid(l);if(!AT.k){var ks=uniq(l,'pk');ks.forEach(function(k,i){var q=l.filter(function(p){return p.pk===k;}),at=ring(q,o,i,ks.length);lead(o,at);pin(at,k,note(q),q.length,pie(q),'U',function(){open(AT.c,k);});});}
else l.forEach(function(p,i){var at=ring(p,o,i,l.length);if(l.length>1)lead(o,at);site(p,at,'U');});}
var b=BAR.getContainer();b.innerHTML='';function step(t,on,go){var e=document.createElement('button');e.type='button';e.textContent=t;if(on)e.setAttribute('aria-current','true');e.addEventListener('click',go);b.appendChild(e);}
step(LB.all,!AT.c,top);if(AT.c){var c=AT.c,k=AT.k,many=uniq(P.filter(function(p){return p.ct===c;}),'pk').length>1;step('\u203a '+c,!k||!many,function(){open(c);});if(k&&many)step('\u203a '+k,true,function(){open(c,k);});}
var h=document.createElement('span');h.textContent=AT.k||z>=NEAR?LB.h3:AT.c?LB.h2:LB.h1;b.appendChild(h);}
function fitAll(){var b=vis().filter(function(p){return p.g!=='epc';});if(!b.length)b=vis();if(b.length)m.fitBounds(b.map(function(p){return [p.lat,p.lon];}),{padding:[46,40],maxZoom:10,animate:false});}
function start(){var c=uniq(vis(),'ct');if(c.length===1)open(c[0]);else top();}
m.on('zoomend',function(){if(AT.c&&m.getZoom()<8)AT={c:null,k:null};if(m._popup&&m._popup.isOpen())m.closePopup();draw();});
"""

CURVE_JS = """<script>window.plCurve=function(){document.querySelectorAll('.pcurve').forEach(function(C){if(C.dataset.on)return;C.dataset.on='1';
var P=JSON.parse(C.dataset.p),W=+C.dataset.w,S=C.querySelector('svg'),G=C.querySelector('.pc-at'),L=G.querySelector('line'),D=G.querySelector('circle'),B=C.querySelector('.pc-tip'),i=P.length-1;
function show(k){i=Math.max(0,Math.min(P.length-1,k));var p=P[i],none=p[3]===null,f=p[1]/W,txt=none?C.dataset.none:p[3].toLocaleString('en-US',{maximumFractionDigits:p[3]<100?1:0})+' '+C.dataset.unit;
G.style.display='';L.setAttribute('x1',p[1]);L.setAttribute('x2',p[1]);D.style.display=none?'none':'';if(!none){D.setAttribute('cx',p[1]);D.setAttribute('cy',p[2]);}
B.hidden=false;B.querySelector('.pc-t').textContent=p[0];B.querySelector('.pc-v').textContent=txt;B.style.left=(f*100)+'%';B.style.transform='translateX('+(f<.5?'14px':'calc(-100% - 14px)')+')';
B.querySelectorAll('.pc-x').forEach(function(x,k){var s=p[4+k];x.lastElementChild.textContent=s;txt+=', '+x.firstElementChild.textContent+' '+s;});
C.setAttribute('aria-valuenow',i);C.setAttribute('aria-valuetext',p[0]+', '+txt);}
function hide(){G.style.display='none';B.hidden=true;}
function at(e){var r=S.getBoundingClientRect(),x=(e.clientX-r.left)/r.width*W,b=0;P.forEach(function(p,k){if(Math.abs(p[1]-x)<Math.abs(P[b][1]-x))b=k;});show(b);}
C.addEventListener('pointermove',at);C.addEventListener('pointerdown',at);C.addEventListener('pointerleave',function(e){if(e.pointerType==='mouse')hide();});
C.addEventListener('focus',function(){if(B.hidden)show(i);});C.addEventListener('blur',hide);
C.addEventListener('keydown',function(e){var d={ArrowRight:1,ArrowUp:1,ArrowLeft:-1,ArrowDown:-1}[e.key];if(!d)return;e.preventDefault();show(i+d);});});};plCurve();</script>"""


def area_chart(series: Sequence[Tuple[str, Optional[float]]], expected: Sequence[Tuple[str, Optional[float]]] = (),
               w: int = 760, h: int = 220, unit: str = "kW", color: str = TEAL, tip: Optional[Tuple[str, str, str]] = None,
               more: Sequence[Tuple[str, Sequence[str]]] = (),
               axis: Optional[Tuple[Sequence[float], float, float, Sequence[Tuple[float, str]], Sequence[float]]] = None) -> str:
    """Today's power curve: filled area (gaps stay gaps), dashed expected. ``tip`` = (name of the value, "no data", name of
    the time axis) adds the box that follows the mouse, finger or arrow keys and reads the power of that moment;
    ``more`` = further lines of that box: (name, one ready text per point of the series).
    ``axis`` = (position of every point, start, end, [(position, label)], [day borders]) for anything but one day in 5-minute
    steps; the names of the points must then be unique, and ``expected`` use them."""
    pts = [(t, v) for t, v in series]
    allv = [v for _, v in pts if v is not None] + [v for _, v in expected if v is not None]
    if not pts or not allv:
        return '<div class="muted small">-</div>'
    times = sorted({t for t, _ in pts} | {t for t, _ in expected})
    t0 = _mins(times[0]) if times and axis is None else 0
    t1 = max(_mins("19:30"), _mins(times[-1])) if axis is None else 0
    at = None if axis is None else dict(zip((t for t, _ in pts), axis[0]))
    if axis:
        t0, t1 = axis[1], axis[2]
    vmax = max(allv) * 1.12 or 1
    pl, pr, pt, pb = 46, 10, 10, 26

    def x(tt):
        return pl + (w - pl - pr) * ((_mins(tt) if at is None else at[tt]) - t0) / max(1, (t1 - t0))

    def y(v):
        return pt + (h - pt - pb) * (1 - v / vmax)
    segs, cur = [], []
    for tt, v in pts:
        if v is None:
            if cur:
                segs.append(cur)
            cur = []
        else:
            cur.append((x(tt), y(v)))
    if cur:
        segs.append(cur)
    body = []
    for k in range(5):
        v = vmax * k / 4
        yy = y(v)
        body.append(f'<line x1="{pl}" x2="{w - pr}" y1="{yy:.1f}" y2="{yy:.1f}" stroke="#e8eeed"/>'
                    f'<text x="{pl - 6}" y="{yy + 4:.1f}" text-anchor="end" font-size="10.5" fill="#7d8b89">{v:,.0f}</text>')
    for p, lab in axis[3] if axis else ():
        body.append(f'<text x="{pl + (w - pl - pr) * (p - t0) / max(1, t1 - t0):.1f}" y="{h - 8}" text-anchor="middle" font-size="10.5" fill="#7d8b89">{e(lab)}</text>')
    for p in axis[4] if axis else ():
        xx = pl + (w - pl - pr) * (p - t0) / max(1, t1 - t0)
        body.append(f'<line x1="{xx:.1f}" x2="{xx:.1f}" y1="{pt}" y2="{h - pb}" stroke="#d5dfdd"/>')
    for hh in range(6, 21, 2) if axis is None else ():
        xx = x(f"{hh:02d}:00")
        if pl <= xx <= w - pr:
            body.append(f'<text x="{xx:.1f}" y="{h - 8}" text-anchor="middle" font-size="10.5" fill="#7d8b89">{hh:02d}:00</text>')
    gid = f"g{len(pts)}_{int(vmax)}_{w}"
    body.append(f'<defs><linearGradient id="{gid}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{color}" stop-opacity=".45"/>'
                f'<stop offset="1" stop-color="{color}" stop-opacity=".03"/></linearGradient></defs>')
    base = y(0)
    for s in segs:
        d = "M" + " L".join(f"{a:.1f},{b:.1f}" for a, b in s)
        body.append(f'<path d="{d} L{s[-1][0]:.1f},{base:.1f} L{s[0][0]:.1f},{base:.1f} Z" fill="url(#{gid})"/>'
                    f'<path d="{d}" fill="none" stroke="{color}" stroke-width="2.2" stroke-linejoin="round"/>')
    if any(v is not None for _, v in expected):
        d, pen = "", "M"
        for tt, v in expected:                                   # a gap in the data stays a gap here too
            d, pen = (d, "M") if v is None else (f"{d}{pen}{x(tt):.1f},{y(v):.1f}", " L")
        body.append(f'<path d="{d}" fill="none" stroke="{DEEP}" stroke-width="1.3" stroke-dasharray="4 4" opacity=".7"/>')
    if segs:
        lx, ly = segs[-1][-1]
        body.append(f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="4.5" fill="{LIME}" stroke="#fff" stroke-width="2"/>')
    body.append(f'<text x="{pl}" y="{pt + 2}" font-size="10.5" fill="#7d8b89" dy="-1">{e(unit)}</text>')
    if tip:
        body.append(_read_at(pt, base))
    svg = f'<svg viewBox="0 0 {w} {h}" width="100%" role="img" aria-label="power curve">{"".join(body)}</svg>'
    if not tip:
        return svg
    return _read_box(svg, [(tt, x(tt), None if v is None else y(v), v) for tt, v in pts], w, unit, tip, more)


def _read_at(top: float, base: float) -> str:
    return (f'<g class="pc-at" style="display:none"><line y1="{top}" y2="{base:.1f}" stroke="#14211f" stroke-width="1.2"/>'
            f'<circle r="5" fill="{DEEP}" stroke="#fff" stroke-width="2"/></g>')


def _read_box(svg: str, pts: Sequence[Tuple[str, float, Optional[float], Optional[float]]], w: int, unit: str, tip: Tuple[str, str, str],
              more: Sequence[Tuple[str, Sequence[str]]]) -> str:
    """The chart with the box that reads it under the mouse. ``pts``: (name, x, y, value) in the units of the drawing."""
    data = json.dumps([[tt, round(xx, 1), None if v is None else round(yy, 1), None if v is None else round(v, 2 if unit == "MWh" else 1), *(m[1][i] for m in more)]
                       for i, (tt, xx, yy, v) in enumerate(pts)])
    lines = "".join(f'<div class="pc-x"><span>{e(name)}</span><b></b></div>' for name, _ in more)
    return (f'<div class="pcurve" tabindex="0" role="slider" aria-label="{e(tip[2])}" aria-valuemin="0" aria-valuemax="{len(pts) - 1}" aria-valuenow="{len(pts) - 1}" '
            f'data-w="{w}" data-unit="{e(unit)}" data-none="{e(tip[1])}" data-p="{e(data)}">{svg}'
            f'<div class="pc-tip" hidden><div class="pc-t"></div><div class="pc-v"></div><div class="pc-n">{e(tip[0])}</div>{lines}</div></div>{CURVE_JS}')


def energy_bars(bars: Sequence[Tuple[str, str, Optional[float], Optional[float]]], unit: str, tip: Tuple[str, str, str],
                more: Sequence[Tuple[str, Sequence[str]]] = (), w: int = 760, h: int = 220) -> str:
    """Energy per day, month or year: (name in the box, name on the axis, value or None, expected or None as a tick)."""
    if not any(v is not None or ex is not None for _n, _a, v, ex in bars):
        return '<div class="muted small">-</div>'
    vmax = max(max(v or 0, ex or 0) for _n, _a, v, ex in bars) * 1.12 or 1
    pl, pr, pt, pb = 46, 10, 10, 26
    bw = (w - pl - pr) / len(bars)
    wide = min(bw * 0.7, 90)
    y = lambda v: pt + (h - pt - pb) * (1 - v / vmax)                                  # noqa: E731
    nd = 0 if vmax >= 20 else 1
    out = "".join(f'<line x1="{pl}" x2="{w - pr}" y1="{y(vmax * k / 4):.1f}" y2="{y(vmax * k / 4):.1f}" stroke="#e8eeed"/>'
                  f'<text x="{pl - 6}" y="{y(vmax * k / 4) + 4:.1f}" text-anchor="end" font-size="10.5" fill="#7d8b89">{vmax * k / 4:,.{nd}f}</text>' for k in range(5))
    pts, every = [], max(1, math.ceil(len(bars) / 11))
    for i, (name, lab, v, ex) in enumerate(bars):
        cx = pl + (i + 0.5) * bw
        pts.append((name, cx, None if v is None else y(v), v))
        if v is not None:
            out += f'<rect x="{cx - wide / 2:.1f}" y="{y(v):.1f}" width="{wide:.1f}" height="{y(0) - y(v):.1f}" rx="2" fill="{TEAL}"/>'
        if ex is not None:
            out += f'<line x1="{cx - wide / 2 - 1:.1f}" x2="{cx + wide / 2 + 1:.1f}" y1="{y(ex):.1f}" y2="{y(ex):.1f}" stroke="{DEEP}" stroke-width="1.6" stroke-dasharray="4 3"/>'
        if i % every == 0:
            out += f'<text x="{cx:.1f}" y="{h - 8}" text-anchor="middle" font-size="10.5" fill="#7d8b89">{e(lab)}</text>'
    out += f'<text x="{pl}" y="{pt + 2}" font-size="10.5" fill="#7d8b89" dy="-1">{e(unit)}</text>' + _read_at(pt, y(0))
    return _read_box(f'<svg viewBox="0 0 {w} {h}" width="100%" role="img" aria-label="energy">{out}</svg>', pts, w, unit, tip, more)


# v438: a new range or detail of the power card is read in the background and only that card changes. Without the script (or
# without an answer) the same links load the page. The choice stays in the address, so the page's own reload keeps it.
RANGE_JS = """<script>(function(){var n=0;function go(u,id){var k=++n,c=document.getElementById('power');if(!c)return location.assign(u);c.setAttribute('aria-busy','true');
fetch(u,{credentials:'same-origin'}).then(function(r){if(!r.ok||r.redirected)throw 0;return r.text();}).then(function(h){if(k!==n)return;
var x=new DOMParser().parseFromString(h,'text/html').getElementById('power');if(!x)throw 0;c.replaceWith(document.adoptNode(x));history.replaceState(null,'',u);if(window.plCurve)plCurve();
var f=id&&document.getElementById(id);if(f)f.focus({preventScroll:true});}).catch(function(){if(k===n)location.assign(u);});}
document.addEventListener('click',function(e){var a=e.target.closest&&e.target.closest('#power a.rg');if(!a||e.metaKey||e.ctrlKey||e.shiftKey||e.button)return;e.preventDefault();go(a.href,a.id);});
document.addEventListener('submit',function(e){var f=e.target;if(f.id!=='rgf')return;e.preventDefault();go(f.getAttribute('action')+'?'+new URLSearchParams(new FormData(f)).toString(),'rgb');});})();</script>"""


def bar_chart(bars: Sequence[Tuple[str, float, Optional[float]]], w: int = 760, h: int = 200,
              unit: str = "kWh", color: str = TEAL) -> str:
    """Daily bars (label, actual, expected-or-None): expected as a tick."""
    if not bars:
        return '<div class="muted small">-</div>'
    vmax = max(max(a, b or 0) for _, a, b in bars) * 1.1 or 1
    pl, pr, pt, pb = 50, 8, 10, 24
    n = len(bars)
    bw = (w - pl - pr) / n
    out = []
    for k in range(5):
        v = vmax * k / 4
        yy = pt + (h - pt - pb) * (1 - v / vmax)
        out.append(f'<line x1="{pl}" x2="{w - pr}" y1="{yy:.1f}" y2="{yy:.1f}" stroke="#e8eeed"/>'
                   f'<text x="{pl - 6}" y="{yy + 4:.1f}" text-anchor="end" font-size="10.5" fill="#7d8b89">{v:,.0f}</text>')
    for i, (lab, a, ex) in enumerate(bars):
        x0 = pl + i * bw + bw * 0.15
        hh = (h - pt - pb) * a / vmax
        y0 = h - pb - hh
        low = ex is not None and ex > 0 and a < 0.85 * ex
        out.append(f'<rect x="{x0:.1f}" y="{y0:.1f}" width="{bw * 0.7:.1f}" height="{hh:.1f}" rx="2" fill="{AMBER if low else color}">'
                   f'<title>{e(lab)}: {a:,.0f} {e(unit)}{"" if ex is None else f" / exp {ex:,.0f}"}</title></rect>')
        if ex:
            ye = h - pb - (h - pt - pb) * ex / vmax
            out.append(f'<line x1="{x0 - 1:.1f}" x2="{x0 + bw * 0.7 + 1:.1f}" y1="{ye:.1f}" y2="{ye:.1f}" stroke="{DEEP}" stroke-width="1.6"/>')
        if n <= 14 or i % max(1, n // 10) == 0:
            out.append(f'<text x="{x0 + bw * 0.35:.1f}" y="{h - 8}" text-anchor="middle" font-size="10" fill="#7d8b89">{e(lab[-5:])}</text>')
    return f'<svg viewBox="0 0 {w} {h}" width="100%" role="img" aria-label="daily energy">{"".join(out)}</svg>'


def donut(share: float, color: str = TEAL, size: int = 86, label: str = "") -> str:
    share = max(0.0, min(1.0, share or 0.0))
    r, c = size / 2 - 7, size / 2
    circ = 2 * math.pi * r
    return (f'<svg width="{size}" height="{size}" viewBox="0 0 {size} {size}"><circle cx="{c}" cy="{c}" r="{r}" fill="none" stroke="#e8eeed" stroke-width="9"/>'
            f'<circle cx="{c}" cy="{c}" r="{r}" fill="none" stroke="{color}" stroke-width="9" stroke-linecap="round" '
            f'stroke-dasharray="{circ * share:.1f} {circ:.1f}" transform="rotate(-90 {c} {c})"/>'
            f'<text x="{c}" y="{c + 5}" text-anchor="middle" font-size="15" font-weight="800" fill="{DEEP}">{e(label)}</text></svg>')


def _mins(hhmm: str) -> int:
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


# v353 - a pin on the plant picture; its tip is the centre of the image (the point the picture is centred on)
MAP_PIN = ('<svg class="satpin" viewBox="0 0 34 46" aria-hidden="true"><path d="M17 0C7.6 0 0 7.5 0 16.8 0 29.4 17 46 17 46s17-16.6 17-29.2C34 7.5 26.4 0 17 0z" '
           'fill="#e5322d" stroke="#fff" stroke-width="2"/><circle cx="17" cy="16.5" r="6.5" fill="#fff"/></svg>')
