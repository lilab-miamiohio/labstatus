#!/usr/bin/env python3
"""Home display for the Li Lab status page (for old browsers such as the
1st-gen Kindle Fire: plain HTTP, no JavaScript).

Fetches each machine's home.json from lilab-miamiohio/labstatus, decrypts it
locally with this machine's own home_priv.pem, and writes a static
www/index.html (meta refresh). Serve www/ on the home LAN with:
    python3 -m http.server 8080 --directory ~/.config/labstatus-home/www
Contents: machine names, CPU/RAM/disk/GPU numbers, project labels, busy program names.

Usage:
  home_display.py --keygen   # once: create home_priv.pem / home_pub.pem
  home_display.py            # fetch, decrypt, write www/index.html
Stdlib + openssl only.
"""
import base64, html, json, os, subprocess, sys, tempfile, time, urllib.request, urllib.error

DIR = os.path.expanduser(os.environ.get("LABSTATUS_HOME_DIR", "~/.config/labstatus-home"))
REPO = "lilab-miamiohio/labstatus"
HOSTS = [("dynastes", "Dynastes"), ("lucanus", "Lucanus"), ("dorcus", "Dorcus"), ("platycerus", "Platycerus")]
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
    out = [f'<td class="c{" bad" if stale else ""}"><h2>{name}</h2>',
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
body{{background:#111418;color:#e8ebef;font-family:sans-serif;font-size:16px;margin:4px}}
h1{{font-size:22px;margin:2px 4px 6px}} h2{{font-size:20px;margin:0}}
table.g{{width:100%;border-spacing:5px 0}}
td.c{{background:#1b2027;vertical-align:top;padding:6px 7px;border-left:6px solid #3fb950;width:25%}}
td.bad{{border-left-color:#f85149}}
.dim{{color:#8b95a1;font-size:13px;margin:0 0 4px}}
.l{{margin-top:5px;font-size:14px}} .r{{float:right;color:#8b95a1}}
.b{{background:#2b323c;height:10px;margin-top:2px}} .b div{{height:10px;font-size:1px;line-height:1px}}
.ph{{margin-top:10px;color:#8b95a1;font-size:14px;text-transform:uppercase}}
.p{{font-size:15px;font-weight:bold;border-top:1px solid #2b323c;padding:2px 0}}
.p .r{{font-weight:normal}}
.f{{color:#8b95a1;font-size:13px;margin:6px 8px}}
table.j{{width:100%;margin-top:5px;font-size:12px;color:#8b95a1;border-collapse:collapse}}
table.j td{{padding:0 4px 0 0;white-space:nowrap}}
</style></head><body>
<h1>Li Lab status <span class="r" style="font-size:16px;font-weight:normal">{now}</span></h1>
<table class="g"><tr>{cards}</tr></table>
<div class="f">Page made {now}; refreshes every 5 min. Machines report every 10 min.</div>
</body></html>
"""


def main():
    if "--keygen" in sys.argv:
        return keygen()
    cards = []
    for h, name in HOSTS:
        try:
            cards.append(card(name, fetch(h), None))
        except Exception as ex:  # one machine failing must not blank the page
            cards.append(card(name, None, str(ex)))
    www = os.path.join(DIR, "www")
    os.makedirs(www, exist_ok=True)
    page = PAGE.format(now=time.strftime("%a %-I:%M %p"), cards="".join(cards))
    fd, tmp = tempfile.mkstemp(dir=www)
    with os.fdopen(fd, "w") as f:
        f.write(page)
    os.chmod(tmp, 0o644)
    os.replace(tmp, os.path.join(www, "index.html"))


if __name__ == "__main__":
    main()
