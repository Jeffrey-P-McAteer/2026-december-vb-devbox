
# VB DevBox Simulator

This python script downloads, creates, and runs a Debian VM suitable for emulating the real hardware we're deploying AI agents and other infrastructure to.

Obviously this will be slower than the real thing, but allows rapid testing of the ansible playbooks.

```bash
uv run run-test-vm.py

# Then in another terminal run commands againt the VM, e.g.

ssh -i ./secrets/admin_id_ed25519 devbox-admin@192.168.250.2

# Type
# Ctrl+A x
# to quit the run-test-vm.py qemu process

```



