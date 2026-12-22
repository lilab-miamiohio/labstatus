#!/usr/bin/env python3
"""Lab status pusher: collect this machine's load/RAM/disk/top jobs, encrypt
with the viewer's PUBLIC key, and force-push to branch data-<host> of
lilab-miamiohio/labstatus. Stdlib + openssl + git only. No secrets needed
except this machine's own deploy key (generated locally).

Config dir (default ~/.config/labstatus):
  viewer_pub.pem   public key of the status page (not secret)
  deploy_key       this machine's GitHub deploy key (generated here, never copied)
  projects.tsv     optional: <path prefix><TAB><project label> (else folder name)
  gpu_cmd          optional: fallback GPU query command if host nvidia-smi fails
  home_pub.pem     optional: public key of the home display; adds home.json (numbers + project labels)
  notes.d/*.txt    optional: one file per project, one line "Project: status" (GitHub page only)
  notes.txt        optional free-text lines shown on the page (keep general)
Usage: labstatus_push.py [--host NAME] [--dry-run]
"""
import base64, json, os, shutil, socket, subprocess, sys, tempfile, time

CFG = os.path.expanduser(os.environ.get("LABSTATUS_DIR", "~/.config/labstatus"))
REPO = "git@github.com:lilab-miamiohio/labstatus.git"


def sh(cmd, **kw):
    return subprocess.run(cmd, check=True, capture_output=True, **kw).stdout


HZ = os.sysconf("SC_CLK_TCK")
SKIP_CMDS = {"claude", "node", "MainThread", "kworker", "sshd", "tmux: server"}


def _proc_times():
    t = {}
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/stat") as f:
                st = f.read()
            rest = st[st.rindex(")") + 2:].split()
            t[int(pid)] = (int(rest[11]) + int(rest[12]), st[st.index("(") + 1:st.rindex(")")])
        except (OSError, ValueError, IndexError):
            pass
    return t


def sample(interval=3.0):
    """Whole-machine busy fraction plus current per-process CPU (in cores)."""
    def snap():
        with open("/proc/stat") as f:
            v = list(map(int, f.readline().split()[1:]))
        return sum(v), v[3] + v[4]
    t1, i1 = snap(); p1 = _proc_times(); time.sleep(interval); t2, i2 = snap(); p2 = _proc_times()
    busy = 1 - (i2 - i1) / max(t2 - t1, 1)
    cores = {pid: ((v[0] - p1[pid][0]) / HZ / interval, v[1]) for pid, v in p2.items() if pid in p1}
    return busy, {pid: c for pid, c in cores.items() if c[0] >= 0.2}


def load_map():
    """projects.tsv: <path prefix><TAB><label>, longest prefix wins."""
    m = []
    fp = os.path.join(CFG, "projects.tsv")
    if os.path.exists(fp):
        for line in open(fp):
            if line.strip() and not line.startswith("#") and "\t" in line:
                a, b = line.rstrip("\n").split("\t", 1)
                m.append((os.path.expanduser(a.strip()).rstrip("/"), b.strip()))
    return sorted(m, key=lambda x: -len(x[0]))


def label_for(cwd, pmap):
    for pre, lab in pmap:
        if cwd == pre or cwd.startswith(pre + "/"):
            return lab
    parts = [x for x in cwd.split("/") if x]
    for root in ("idea-stage", "paper-stage", "ARIS", "zhengli"):
        if root in parts and parts.index(root) + 1 < len(parts):
            return parts[parts.index(root) + 1]
    return parts[-1] if parts else "/"


def projects(cores):
    """Group busy processes by project folder (from each process's working dir)."""
    pmap, agg = load_map(), {}
    for pid, (c, comm) in cores.items():
        if comm in SKIP_CMDS:
            continue
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
            lab = label_for(cwd, pmap)
        except OSError:
            try:
                import pwd
                lab = "other user: " + pwd.getpwuid(os.stat(f"/proc/{pid}").st_uid).pw_name
            except Exception:
                continue
        a = agg.setdefault(lab, {"project": lab, "cores": 0.0, "procs": 0, "tools": {}})
        a["cores"] += c; a["procs"] += 1
        a["tools"][comm] = a["tools"].get(comm, 0) + c
    out = sorted(agg.values(), key=lambda x: -x["cores"])
    for a in out:
        a["cores"] = round(a["cores"], 1)
        a["tools"] = [k for k, _ in sorted(a["tools"].items(), key=lambda kv: -kv[1])[:3]]
    return [a for a in out if a["cores"] >= 0.5][:8]


def meminfo():
    d = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":")
            d[k] = int(v.split()[0]) * 1024
    return d["MemTotal"], d["MemAvailable"]


def disks():
    out = sh(["df", "-P", "-B1", "-x", "tmpfs", "-x", "devtmpfs", "-x", "squashfs",
              "-x", "overlay", "-x", "efivarfs", "-x", "nfs", "-x", "nfs4",
              "-x", "autofs"], timeout=30).decode().splitlines()[1:]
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


def nas_disks():
    """NFS mounts listed in /etc/fstab, each checked with a short time limit so
    a NAS that is off can't hang the status update. The page shows them on a
    separate NAS card, so they are not in "disks"."""
    res = []
    try:
        rows = [l.split() for l in open("/etc/fstab") if l.strip() and not l.startswith("#")]
    except OSError:
        return res
    for r in rows:
        if len(r) < 3 or r[2] not in ("nfs", "nfs4"):
            continue
        d = {"share": r[0].rstrip("/").split("/")[-1], "mount": r[1], "ok": False}
        try:
            p = sh(["timeout", "-s", "KILL", "10", "df", "-P", "-B1", "-t", "nfs", "-t", "nfs4", r[1]],
                   timeout=20).decode().splitlines()[1].split()
            d.update(ok=True, size=int(p[1]), used=int(p[2]), avail=int(p[3]))
        except Exception:
            pass
        res.append(d)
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
    """nvidia-smi on the host; if that fails, an optional fallback command in
    gpu_cmd (one line, e.g. `apptainer exec --nv /path/x.sif nvidia-smi`)."""
    q = ["--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu", "--format=csv,noheader,nounits"]
    cmds = []
    if shutil.which("nvidia-smi"):
        cmds.append(["nvidia-smi"])
    fp = os.path.join(CFG, "gpu_cmd")
    if os.path.exists(fp) and open(fp).read().strip():
        cmds.append(open(fp).read().split())
    if not cmds:
        return None
    for c in cmds:
        try:
            out = sh(c + q, timeout=60).decode().strip()
            rows = [dict(zip(["name", "util", "mem_used", "mem_total", "temp"], [x.strip() for x in l.split(",")]))
                    for l in out.splitlines() if l.count(",") in (3, 4)]  # temp optional (fallbacks)
            if rows:
                return rows
        except Exception:
            pass
    return "unavailable"


def collect(host):
    busy, cores = sample()
    tot, avail = meminfo()
    pnotes = []  # notes.d/<project>.txt: one line per project, written by that project's session
    nd = os.path.join(CFG, "notes.d")
    if os.path.isdir(nd):
        for fn in sorted(os.listdir(nd)):
            fp = os.path.join(nd, fn)
            if fn.endswith(".txt") and os.path.isfile(fp):
                lines = [l.strip() for l in open(fp, errors="replace") if l.strip()]
                if lines:
                    name, _, text = lines[0].partition(":")
                    if not text:
                        name, text = fn[:-4].replace("_", " "), lines[0]
                    pnotes.append({"project": name.strip()[:40], "text": text.strip()[:300],
                                   "time": int(os.path.getmtime(fp))})
    notes = ""
    np = os.path.join(CFG, "notes.txt")
    if os.path.exists(np):
        notes = open(np).read()[:4000]
    return {
        "host": host, "time": int(time.time()), "ncpu": os.cpu_count(),
        "load": os.getloadavg(), "busy": round(busy, 3),
        "projects": projects(cores),
        "mem_total": tot, "mem_avail": avail, "disks": disks(), "nas": nas_disks(),
        "jobs": top_jobs(), "gpu": gpu(), "notes": notes, "pnotes": pnotes,
        "uptime": float(open("/proc/uptime").read().split()[0]),
    }


def encrypt(data: bytes, pub="viewer_pub.pem") -> dict:
    key, iv = os.urandom(32), os.urandom(16)
    ct = sh(["openssl", "enc", "-aes-256-cbc", "-K", key.hex(), "-iv", iv.hex(), "-nosalt"], input=data)
    wk = sh(["openssl", "pkeyutl", "-encrypt", "-pubin", "-inkey", os.path.join(CFG, pub),
             "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256",
             "-pkeyopt", "rsa_mgf1_md:sha256"], input=key)
    b = lambda x: base64.b64encode(x).decode()
    return {"v": 1, "k": b(wk), "iv": b(iv), "ct": b(ct)}


def home_view(s):
    """Stripped copy for the home display: numbers, project labels and busy
    program names (no arguments, paths or notes)."""
    h = {k: s[k] for k in ("host", "time", "ncpu", "busy", "mem_total", "mem_avail", "disks", "gpu")}
    h["projects"] = [{"project": p["project"], "cores": p["cores"]} for p in s.get("projects", [])]
    h["jobs"] = [{k: j[k] for k in ("cmd", "cpu", "rss", "etime", "user")} for j in s.get("jobs", [])[:8]]
    return h


def push(host, files):
    env = dict(os.environ, GIT_SSH_COMMAND=f"ssh -i {os.path.join(CFG, 'deploy_key')} "
               "-o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=accept-new")
    with tempfile.TemporaryDirectory() as d:
        for name, blob in files.items():
            with open(os.path.join(d, name), "w") as f:
                json.dump(blob, f)
        g = lambda *a: sh(["git", "-C", d, *a], env=env, timeout=120)
        g("init", "-q"); g("checkout", "-q", "--orphan", "data")
        g("add", *files)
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
    files = {"status.json": encrypt(json.dumps(s).encode())}
    if os.path.exists(os.path.join(CFG, "home_pub.pem")):  # optional home display key
        files["home.json"] = encrypt(json.dumps(home_view(s)).encode(), "home_pub.pem")
    push(host, files)


if __name__ == "__main__":
    main()
