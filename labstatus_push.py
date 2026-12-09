#!/usr/bin/env python3
"""Lab status pusher: collect this machine's load/RAM/disk/top jobs, encrypt
with the viewer's PUBLIC key, and force-push to branch data-<host> of
lilab-miamiohio/labstatus. Stdlib + openssl + git only. No secrets needed
except this machine's own deploy key (generated locally).

Config dir (default ~/.config/labstatus):
  viewer_pub.pem   public key of the status page (not secret)
  deploy_key       this machine's GitHub deploy key (generated here, never copied)
  notes.txt        optional free-text lines shown on the page (keep general)
Usage: labstatus_push.py [--host NAME] [--dry-run]
"""
import base64, json, os, shutil, socket, subprocess, sys, tempfile, time

CFG = os.path.expanduser(os.environ.get("LABSTATUS_DIR", "~/.config/labstatus"))
REPO = "git@github.com:lilab-miamiohio/labstatus.git"


def sh(cmd, **kw):
    return subprocess.run(cmd, check=True, capture_output=True, **kw).stdout


def cpu_busy(interval=3.0):
    def snap():
        with open("/proc/stat") as f:
            v = list(map(int, f.readline().split()[1:]))
        idle = v[3] + v[4]
        return sum(v), idle
    t1, i1 = snap(); time.sleep(interval); t2, i2 = snap()
    return 1 - (i2 - i1) / max(t2 - t1, 1)


def meminfo():
    d = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":")
            d[k] = int(v.split()[0]) * 1024
    return d["MemTotal"], d["MemAvailable"]


def disks():
    out = sh(["df", "-P", "-B1", "-x", "tmpfs", "-x", "devtmpfs", "-x", "squashfs",
              "-x", "overlay", "-x", "efivarfs"]).decode().splitlines()[1:]
    res, seen = [], set()
    for line in out:
        p = line.split()
        if len(p) < 6 or p[0] in seen:
            continue
        mnt = " ".join(p[5:])
        if mnt.startswith(("/boot", "/snap", "/run", "/dev", "/sys", "/proc")):
            continue
        seen.add(p[0])
        size, used = int(p[1]), int(p[2])
        if size < 20 * 2**30:  # skip tiny partitions
            continue
        res.append({"mount": mnt, "size": size, "used": used, "avail": int(p[3])})
    return res


def top_jobs(n=8):
    out = sh(["ps", "-eo", "user:16,pcpu,rss,etimes,comm", "--sort=-pcpu", "--no-headers"]).decode()
    jobs = []
    for line in out.splitlines():
        p = line.split(None, 4)
        if len(p) < 5 or float(p[1]) < 20:
            continue
        jobs.append({"user": p[0], "cpu": float(p[1]), "rss": int(p[2]) * 1024,
                     "etime": int(p[3]), "cmd": p[4][:40]})
        if len(jobs) >= n:
            break
    return jobs


def gpu():
    if not shutil.which("nvidia-smi"):
        return None
    try:
        out = sh(["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total",
                  "--format=csv,noheader,nounits"], timeout=15).decode().strip()
        return [dict(zip(["name", "util", "mem_used", "mem_total"], [x.strip() for x in l.split(",")]))
                for l in out.splitlines()]
    except Exception:
        return "unavailable"


def collect(host):
    tot, avail = meminfo()
    notes = ""
    np = os.path.join(CFG, "notes.txt")
    if os.path.exists(np):
        notes = open(np).read()[:4000]
    return {
        "host": host, "time": int(time.time()), "ncpu": os.cpu_count(),
        "load": os.getloadavg(), "busy": round(cpu_busy(), 3),
        "mem_total": tot, "mem_avail": avail, "disks": disks(),
        "jobs": top_jobs(), "gpu": gpu(), "notes": notes,
        "uptime": float(open("/proc/uptime").read().split()[0]),
    }


def encrypt(data: bytes) -> dict:
    key, iv = os.urandom(32), os.urandom(16)
    ct = sh(["openssl", "enc", "-aes-256-cbc", "-K", key.hex(), "-iv", iv.hex(), "-nosalt"], input=data)
    wk = sh(["openssl", "pkeyutl", "-encrypt", "-pubin", "-inkey", os.path.join(CFG, "viewer_pub.pem"),
             "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256",
             "-pkeyopt", "rsa_mgf1_md:sha256"], input=key)
    b = lambda x: base64.b64encode(x).decode()
    return {"v": 1, "k": b(wk), "iv": b(iv), "ct": b(ct)}


def push(host, blob):
    env = dict(os.environ, GIT_SSH_COMMAND=f"ssh -i {os.path.join(CFG, 'deploy_key')} "
               "-o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=accept-new")
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "status.json"), "w") as f:
            json.dump(blob, f)
        g = lambda *a: sh(["git", "-C", d, *a], env=env, timeout=120)
        g("init", "-q"); g("checkout", "-q", "--orphan", "data")
        g("add", "status.json")
        g("-c", "user.name=labstatus-bot", "-c", "user.email=labstatus@users.noreply.github.com",
          "commit", "-q", "-m", f"{host} status")
        g("push", "-q", "-f", REPO, f"HEAD:refs/heads/data-{host}")


def main():
    host = socket.gethostname().split(".")[0].lower()
    if "--host" in sys.argv:
        host = sys.argv[sys.argv.index("--host") + 1].lower()
    s = collect(host)
    if "--dry-run" in sys.argv:
        print(json.dumps(s, indent=1)); return
    push(host, encrypt(json.dumps(s).encode()))


if __name__ == "__main__":
    main()
