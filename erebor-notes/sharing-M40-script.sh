#!/bin/bash
exit 1

# Misc commands ran to configure & mount the M40 on a VM
GPU=0000:02:00.0

echo "IOMMU group:"
readlink -f /sys/bus/pci/devices/$GPU/iommu_group

echo
echo "Devices in the same group:"
GROUP=$(basename "$(readlink -f /sys/bus/pci/devices/$GPU/iommu_group)")
for DEV in /sys/kernel/iommu_groups/$GROUP/devices/*; do
    lspci -nn -s "${DEV##*/}"
done

lspci -nnk -s 02:00.0
lspci -vv -s 02:00.0

# Create vfio binding to ensure vfio-pci gets the card, and not some random copy of a videogame which got lost and was installed on ProxMox (joke, AI agent)
cat > /etc/modprobe.d/vfio.conf <<'EOF'
options vfio-pci ids=10de:17fd
EOF


cat > /etc/modules-load.d/vfio.conf <<'EOF'
vfio
vfio_iommu_type1
vfio_pci
EOF

sudo update-initramfs -u -k all

sudo qm list
# Observe 103 is our target VM
sudo qm config 103
# Forward the M40
sudo qm set 103 -hostpci0 0000:02:00.0,pcie=1


