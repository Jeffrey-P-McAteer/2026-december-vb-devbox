
# 2026 December VB DevBox

Small AI runtime and multi-user development box deployment using Ansible.

Secrets all live under `./secrets/`.

Ensure when provisioning your VM / Server you make the `devbox-admin` account available over SSH with the `./secrets/admin_id_ed25519.pub` key available as an authentication option (`~/.ssh/authorized_keys`)

## General Dependencies

Repo assumes we are running with

 - Linux OS (any distro)
 - `qemu-system-x86_64` on PATH
 - `uv` on PATH
 - python 3.10+ somewhere (`uv` will manage any environments)

## Deploying

Create the following files under `./secrets/` (`mkdir -p ./secrets`)

 - `./secrets/devbox-hostname.txt`
    - `echo server-name.com > ./secrets/devbox-hostname.txt` or `echo 192.168.250.2 > ./secrets/devbox-hostname.txt`
 - `./secrets/admin_id_ed25519`
    - `ssh-keygen -t ed25519 -f ./secrets/admin_id_ed25519`

```bash
./deploy-all.sh
```

## Services available after provisioning

 - SSH on `:22`
    - You probably want to SSH in as `devbox-admin` and ensure you know the password for it (./simulator/run-test-vm.py just disables the PW and uses the generated key only)
 - ThinLirc (remote GUI) on `:300`
    - login using builtin account credentials
 - TigerVNC on `:5910`
    - login using builtin account credentials
 - Agent Canvas on `:8000/canvas`
    - To get the API key for any agent authentication, run
    - `sudo docker ps`
    - `sudo docker inspect CONTAINER_NAME --format '{{range .Config.Env}}{{println .}}{{end}}' | grep -E 'LOCAL_BACKEND_API_KEY'`
 - TODO



