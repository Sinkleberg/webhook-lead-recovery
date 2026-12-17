"""Build a static comparison from the saved, fictional replay results."""
import sys
import html
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
data = json.loads((ROOT / "example/summary.json").read_text(encoding="utf-8"))
before = data["comparison"]["naive"]
after = data["comparison"]["replay_safe"]
rerun = data["rerun"]
holds = data["review"]["total"]
if not (before["destination_rows"] == 5 and holds == 4 and data["passed"] and rerun["state_unchanged"] and
        before["distinct_leads"] == after["distinct_leads"] == 2 and
        after["duplicate_rows"] == 0 and rerun["deliveries"] == rerun["replayed"]):
    raise ValueError("Expected a passing two-lead replay run")


def panel(result, label, mode):
    rows = []
    for key, count in sorted(result["rows_per_lead"].items()):
        marks = '<b>1</b>' + ''.join('<b class="extra">+1</b>' for _ in range(count - 1))
        noun = "row" if count == 1 else "rows"
        rows.append(f'<div class="row"><code>{html.escape(key)}</code>'
                    f'<span class="marks">{marks}</span><span>{count} {noun}</span></div>')
    duplicates = result["duplicate_rows"]
    return f"""<article class="{mode}">
    <header>{label}<span>{result["destination_rows"]} rows saved</span></header>
    <div class="total">{duplicates}<strong>duplicate rows</strong></div>
    {''.join(rows)}
    </article>"""


page = """<!doctype html><html lang="en"><meta charset="utf-8">
<title>Webhook replay report</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f3f5f2;color:#102d33;font-family:"Segoe UI",Arial,sans-serif}
main{width:1440px;height:960px;padding:62px 76px 54px}
nav,header,.row,footer,.band{display:flex;align-items:center;justify-content:space-between}
nav,footer{font:600 18px "Segoe UI",sans-serif;letter-spacing:2px;color:#446064}
nav div{display:flex;gap:14px;align-items:center}
svg{display:block}h1{font-size:72px;letter-spacing:-3.5px;line-height:1.1;margin:33px 0 19px}
p{margin:0;font-size:28px;line-height:1.4;color:#486267}
section{display:grid;grid-template-columns:1fr 1fr;gap:26px;margin:44px 0 27px}
article{background:white;border:1px solid #d6e0dc;border-radius:22px;padding:32px 38px 22px}
.after{background:#e0f5e9;border-color:#b7dece}
header{font-size:25px;font-weight:650;letter-spacing:-.4px}
header span{font-size:21px;font-weight:500;letter-spacing:0}
.total{display:flex;gap:24px;align-items:baseline;font-weight:700;font-size:106px;line-height:1.1;margin:17px 0 31px;color:#af492c}
.after .total{color:#006e52}strong{font-size:33px;letter-spacing:-1px;font-weight:600}
.row{border-top:1px solid #16383d24;height:75px;font-size:22px;color:#365158}
code{font:500 23px Consolas,monospace;color:#112d35}.marks{flex:1;display:flex;gap:9px;margin-left:44px}
b{background:#244a51;color:white;border-radius:9px;width:57px;line-height:38px;text-align:center;font-size:19px}
.after b{background:#057856}.extra{background:#f9ded3;color:#9b3c23}
.band{background:#12343a;color:#fff;border-radius:18px;height:128px;padding:0 40px;gap:20px}
.band div{display:flex;align-items:center;gap:18px;font-size:23px;font-weight:500}
.band strong{font-size:40px;color:#9befc9;font-weight:650}
footer{margin-top:30px;font-size:17px;letter-spacing:1px}footer span{font-weight:400;letter-spacing:0;font-size:20px}
</style><main>
<nav><div><svg width="47" height="36" viewBox="0 0 47 36" fill="none" stroke="#006e52" stroke-width="4" stroke-linecap="round">
<path d="M3 5h8c9 0 10 13 20 13h11M3 31h8c9 0 10-13 20-13M35 11l7 7-7 7"/></svg>WEBHOOK RECOVERY</div>PYTHON &nbsp; / &nbsp; SQLITE</nav>
<h1>Two leads. Zero duplicates after retry.</h1>
<p>Five deliveries represented two leads. Four more were flagged for review.</p>
<section>"""
page += panel(before, "Before · blind inserts", "before")
page += panel(after, "After · replay protection", "after")
page += f"""</section><div class="band">
<div><strong>{rerun["replayed"]}/{rerun["deliveries"]}</strong> deliveries replayed</div>
<div><strong>{holds}</strong> held for review</div>
<div><strong>0</strong> changes on rerun</div>
</div><footer>OFFLINE TEST &nbsp; / &nbsp; FICTIONAL DATA<span>Includes a lost response after saving and simultaneous retries.</span></footer>
</main></html>"""
sys.stdout.buffer.write(page.encode("utf-8"))
