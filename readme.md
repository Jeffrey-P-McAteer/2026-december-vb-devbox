
# 2026 December VB DevBox

Small AI runtime and multi-user development box deployment using Ansible.

Secrets all live under `./secrets/`

## General Dependencies

Repo assumes we are running with

 - Linux OS (any distro)
 - `qemu-system-x86_64` on PATH
 - `uv` on PATH
 - python 3.10+ somewhere (`uv` will manage any environments)

## Deploying

Create the following files under `./secrets/` (`mkdir -p ./secrets`)

 - `./secrets/devbox-hostname.txt`
    - `echo server-name.com > ./secrets/devbox-hostname.txt` or `echo 192.168.100.123 > ./secrets/devbox-hostname.txt`
 - `./secrets/admin_id_ed25519`
    - `ssh-keygen -t ed25519 -f ./secrets/admin_id_ed25519`

```bash
./deploy-all.sh
```


