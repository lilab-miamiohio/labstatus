#!/usr/bin/env python3
"""Home display for the Li Lab status page (for old browsers such as the
1st-gen Kindle Fire: plain HTTP, no JavaScript).

Fetches each machine's home.json from lilab-miamiohio/labstatus, decrypts it
locally with this machine's own home_priv.pem, and writes a static
www/index.html (meta refresh). Serve www/ on the home LAN with:
    python3 -m http.server 8080 --directory ~/.config/labstatus-home/www
Contents: machine names, CPU/RAM/disk/GPU numbers, project labels, busy program names.
The "local" entry (this machine) is read directly and never leaves it.

Usage:
  home_display.py --keygen   # once: create home_priv.pem / home_pub.pem
  home_display.py            # fetch, decrypt, write www/index.html
Stdlib + openssl only.
"""
import base64, html, json, os, subprocess, sys, tempfile, time, urllib.request, urllib.error

DIR = os.path.expanduser(os.environ.get("LABSTATUS_HOME_DIR", "~/.config/labstatus-home"))
REPO = "lilab-miamiohio/labstatus"
# ("local", name) = this machine itself, read directly (needs labstatus_push.py next to this script)
HOSTS = [("dynastes", "Dynastes"), ("lucanus", "Lucanus"), ("local", "Iris"), ("dorcus", "Dorcus")]
PRIV = os.path.join(DIR, "home_priv.pem")
G = 2 ** 30


def run(cmd, data=None):
    return subprocess.run(cmd, input=data, check=True, capture_output=True).stdout


def keygen():
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    if os.path.exists(PRIV):
        sys.exit("home_priv.pem already exists; not overwriting")
    old = os.umask(0o077)
    run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072", "-out", PRIV])
    os.umask(old)
    run(["openssl", "pkey", "-in", PRIV, "-pubout", "-out", os.path.join(DIR, "home_pub.pem")])
    print(open(os.path.join(DIR, "home_pub.pem")).read())


def local_status(name):
    """Stats of this machine, read directly; nothing is sent anywhere."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    import labstatus_push as L
    return L.home_view(L.collect(name.lower()))


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "lilab-home-display"})
    return urllib.request.urlopen(req, timeout=30).read()


def fetch(h):
    try:   # GitHub API (fresh); raw CDN as fallback if rate-limited
        j = json.loads(get(f"https://api.github.com/repos/{REPO}/contents/home.json?ref=data-{h}"))
        blob = json.loads(base64.b64decode(j["content"]))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        try:
            blob = json.loads(get(f"https://raw.githubusercontent.com/{REPO}/data-{h}/home.json?t={int(time.time())}"))
        except urllib.error.HTTPError as e2:
            if e2.code == 404:
                return None
            raise
    d = base64.b64decode
    key = run(["openssl", "pkeyutl", "-decrypt", "-inkey", PRIV, "-pkeyopt", "rsa_padding_mode:oaep",
               "-pkeyopt", "rsa_oaep_md:sha256", "-pkeyopt", "rsa_mgf1_md:sha256"], d(blob["k"]))
    pt = run(["openssl", "enc", "-d", "-aes-256-cbc", "-K", key.hex(), "-iv", d(blob["iv"]).hex()], d(blob["ct"]))
    return json.loads(pt)


WMO = {0: "Clear", 1: "Mostly clear", 2: "Partly cloudy", 3: "Overcast", 45: "Fog", 48: "Freezing fog",
       51: "Light drizzle", 53: "Drizzle", 55: "Heavy drizzle", 56: "Freezing drizzle", 57: "Freezing drizzle",
       61: "Light rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain",
       71: "Light snow", 73: "Snow", 75: "Heavy snow", 77: "Snow grains", 80: "Rain showers", 81: "Rain showers",
       82: "Heavy showers", 85: "Snow showers", 86: "Heavy snow showers", 95: "Thunderstorm",
       96: "Thunderstorm, hail", 99: "Thunderstorm, hail"}
WX_URL = ("https://api.open-meteo.com/v1/forecast?latitude=39.10&longitude=-84.51"
          "&current=temperature_2m,weather_code&daily=temperature_2m_max,temperature_2m_min,"
          "weather_code,precipitation_probability_max&timezone=America%2FNew_York&forecast_days=1")


def weather():
    """Cincinnati weather in Celsius (Open-Meteo, no key). Empty string on any failure."""
    try:
        w = json.loads(get(WX_URL))
        d, c = w["daily"], w["current"]
        txt = (f'Cincinnati <b>{round(c["temperature_2m"])}&deg;C</b> &middot; {WMO.get(c["weather_code"], "")}'
               f' &middot; today {round(d["temperature_2m_min"][0])}&ndash;{round(d["temperature_2m_max"][0])}&deg;C')
        p = d.get("precipitation_probability_max", [None])[0]
        if p is not None and p >= 30:
            txt += f" &middot; {p}% rain/snow"
        return txt
    except Exception:
        return ""


def color(p):
    return "#f85149" if p >= 90 else "#d29922" if p >= 80 else "#3fb950"


def bar(label, right, pct):
    pct = max(0.0, min(100.0, pct))
    return (f'<div class="l"><span class="r">{right}</span>{label}</div>'
            f'<div class="b"><div style="width:{pct:.0f}%;background:{color(pct)}">&nbsp;</div></div>')


def ago(t):
    m = int((time.time() - t) / 60)
    return "just now" if m < 1 else f"{m} min ago" if m < 60 else f"{m // 60} h ago" if m < 1440 else f"{m // 1440} d ago"


def card(name, s, err):
    e = html.escape
    if err:
        return f'<td class="c bad"><h2>{name}</h2><p class="dim">Could not load</p></td>'
    if s is None:
        return f'<td class="c bad"><h2>{name}</h2><p class="dim">Not reporting yet</p></td>'
    stale = time.time() - s["time"] > 25 * 60
    out = [f'<td class="c{" iris" if name == "Iris" else ""}{" bad" if stale else ""}"><h2>{name}</h2>',
           f'<p class="dim">{"NO UPDATE " if stale else "updated "}{ago(s["time"])}</p>']
    out.append(bar("CPU", f'{s["busy"] * s["ncpu"]:.0f} / {s["ncpu"]} threads', s["busy"] * 100))
    used = s["mem_total"] - s["mem_avail"]
    out.append(bar("RAM", f'{used / G:.0f} / {s["mem_total"] / G:.0f} GB', used / s["mem_total"] * 100))
    for d in s["disks"]:
        p = d["used"] / d["size"] * 100
        free = d["avail"] / G
        out.append(bar("Disk " + e(d["mount"].split("/")[-1] or "/"), f'{p:.0f}% &middot; {free / 1024:.1f} TB free' if free >= 1024 else f'{p:.0f}% &middot; {free:.0f} GB free', p))
    if isinstance(s.get("gpu"), list):
        for g in s["gpu"]:
            mp = float(g["mem_used"]) / float(g["mem_total"]) * 100
            try:
                u = float(g["util"]); txt = f'{u:.0f}% &middot; '
            except (TypeError, ValueError, KeyError):
                u, txt = mp, ""
            tt = ""
            try:
                tc = float(g.get("temp", ""))
                tt = f' &middot; <span style="color:{"#f85149" if tc >= 85 else "#d29922" if tc >= 75 else "#8b95a1"}">{tc:.0f}&deg;C</span>'
            except (TypeError, ValueError):
                pass
            out.append(bar("GPU", f'{txt}{float(g["mem_used"]) / 1024:.1f} / {float(g["mem_total"]) / 1024:.0f} GB{tt}', u))
    if s.get("projects"):
        out.append('<div class="ph">By project</div>')
        for p in s["projects"]:
            out.append(f'<div class="p"><span class="r">{p["cores"]:.0f} thr</span>{e(p["project"])}</div>')
    else:
        out.append('<div class="ph">No busy projects</div>')
    if s.get("jobs"):
        out.append('<table class="j">')
        for j in s["jobs"]:
            et = j["etime"]
            dur = "&lt;1m" if et < 60 else f"{et // 60}m" if et < 3600 else f"{et / 3600:.1f}h" if et < 86400 else f"{et / 86400:.1f}d"
            gb = j["rss"] / G
            mem = f"{gb:.0f}G" if gb >= 10 else f"{gb:.1f}G" if gb >= 0.1 else f"{j['rss'] / 2**20:.0f}M"
            out.append(f'<tr><td>{e(j["cmd"][:16])}</td><td>{j["cpu"]:.0f}%</td><td>{mem}</td>'
                       f'<td>{dur}</td><td>{e(j["user"][:9])}</td></tr>')
        out.append('</table>')
    out.append("</td>")
    return "".join(out)


PAGE = """<html><head><meta http-equiv="refresh" content="300">
<meta name="viewport" content="width=device-width">
<title>Li Lab status</title>
<style>
body{{background:#111418;color:#e8ebef;font-family:sans-serif;font-size:{fs}px;margin:6px}}
h1{{font-size:22px;margin:2px 4px 6px}} h2{{font-size:{h2}px;margin:0}}
table.g{{width:100%;border-spacing:{gap}px 0}}
td.c{{background:#1b2027;vertical-align:top;padding:{pad};border-left:6px solid #3fb950;width:{w}%}}
td.iris{{border-left-color:#2bb3c0;background:#172a2f}} td.iris h2{{color:#5fd4df}}
td.bad{{border-left-color:#f85149}}
.dim{{color:#8b95a1;font-size:{dim}px;margin:0 0 4px}}
.l{{margin-top:6px;font-size:{l}px}} .r{{float:right;color:#8b95a1}}
.b{{background:#2b323c;height:10px;margin-top:2px}} .b div{{height:10px;font-size:1px;line-height:1px}}
.ph{{margin-top:10px;color:#8b95a1;font-size:14px;text-transform:uppercase}}
.p{{font-size:{p}px;font-weight:bold;border-top:1px solid #2b323c;padding:2px 0}}
.p .r{{font-weight:normal}}
.f{{color:#8b95a1;font-size:13px;margin:6px 8px}}
h1 b{{color:#e8ebef}}
.alert{{background:#3a1214;border:2px solid #f85149;color:#ffd7d5;font-size:{l}px;padding:8px 12px;margin:0 4px 8px}}
.alert b{{color:#ffffff}}
table.j{{width:100%;margin-top:6px;font-size:{j}px;color:#8b95a1;border-collapse:collapse}}
table.j td{{padding:0 4px 0 0;white-space:nowrap}}
</style></head><body>
<h1>Li Lab status <span class="r" style="font-size:16px;font-weight:normal">{wx} &nbsp; {now}</span></h1>
{alert}<table class="g"><tr>{cards}</tr></table>
<div class="f">Page made {now}; refreshes every 5 min. Machines report every 10 min.</div>
</body></html>
"""


def main():
    if "--keygen" in sys.argv:
        return keygen()
    # --demo HOST writes demo.html pretending HOST went silent 40 min ago (index.html untouched)
    demo = sys.argv[sys.argv.index("--demo") + 1] if "--demo" in sys.argv else None
    cards, down = [], []
    for h, name in HOSTS:
        try:
            s = local_status(name) if h == "local" else fetch(h)
            if s is not None and h == demo:
                s["time"] = time.time() - 40 * 60
            if s is not None and time.time() - s["time"] > 25 * 60:
                down.append(f'<b>{name}</b>: last heard {time.strftime("%a %-I:%M %p", time.localtime(s["time"]))} ({ago(s["time"])})')
            cards.append(card(name, s, None))
        except Exception as ex:  # one machine failing must not blank the page
            cards.append(card(name, None, str(ex)))
    alert = ""
    if down:
        alert = (f'<div class="alert">&#9888; <b>Machine{"s" if len(down) > 1 else ""} not reporting</b> &mdash; '
                 f'possible power outage, network loss or crash. Check on site.{" <i>(DEMO &mdash; not real)</i>" if demo else ""}'
                 f'<br>{"<br>".join(down)}</div>')
    www = os.path.join(DIR, "www")
    os.makedirs(www, exist_ok=True)
    n = len(HOSTS)
    sz = (dict(fs=19, h2=24, gap=8, pad="8px 10px", dim=15, l=17, p=18, j=14) if n <= 3 else
          dict(fs=16, h2=20, gap=5, pad="6px 7px", dim=13, l=14, p=15, j=12))
    page = PAGE.format(now=time.strftime("%b %-d &middot; %a %-I:%M %p"), cards="".join(cards), wx=weather(), alert=alert,
                       w=100 // n, **sz)
    fd, tmp = tempfile.mkstemp(dir=www)
    with os.fdopen(fd, "w") as f:
        f.write(page)
    os.chmod(tmp, 0o644)
    os.replace(tmp, os.path.join(www, "demo.html" if demo else "index.html"))


if __name__ == "__main__":
    main()
