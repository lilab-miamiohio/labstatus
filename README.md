# Li Lab status page

Encrypted machine-status page. Each lab machine runs `labstatus_push.py` from cron. The script encrypts that machine's load, RAM, disk and busy-job stats with `viewer_pub.pem` and force-pushes them to branch `data-<host>`. The page decrypts them in the browser with a passphrase. Nothing readable is stored in this repo.

Optional `notes.d/<project>.txt` holds one line, "Project: status", per project. It is shown on the main page only, encrypted.

Optional `projects.tsv` (path prefix, tab, label) names the project groups. Without it, the folder name is used.

Add a machine:
1. Generate a local deploy key: `ssh-keygen -t ed25519 -N "" -f ~/.config/labstatus/deploy_key`.
2. Add its public key as a write deploy key on this repo.
3. Copy `viewer_pub.pem` and `labstatus_push.py` from this repo into `~/.config/labstatus/`.
4. Add the cron line: `*/10 * * * * python3 ~/.config/labstatus/labstatus_push.py --host NAME`
