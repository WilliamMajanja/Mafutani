#!/usr/bin/env bash
# Mafutani Pi 5 desktop/gaming bring-up: KDE Plasma + Terminator,
# Mesa/Vulkan, Wine 10 + Box64, unimatrix, OpenCode, sddm auto-login.
#
# Verified build (Debian Trixie, rpt kernel) — this exact sequence
# produced the working "ultimate rig" on administrator@mafutani.
#
#   sudo bash scripts/pi_desktop.sh
#
# Notes from the field (things that bit us, so you don't repeat them):
#   * hailo-h10-all must install BEFORE the kernel upgrade, or rebuild
#     the PCIe driver with DKMS afterwards (see the kernel-upgrade
#     block at the end).
#   * kde-plasma-desktop installs KDE but does NOT switch the display
#     manager: disable lightdm and enable sddm explicitly.
#   * The Hailo-10H is an NPU (40 TOPS AI compute), not a rendering
#     GPU: games render on the Pi's VideoCore VII via Mesa/v3dv; Wine
#     10 (arm64 + ARM64EC) plus Box64 provide the Windows compat layer.

set -euo pipefail
export DEBIAN_FRONTEND=noninteractive

echo "== 1/7 Hailo-10H AI HAT (NPU) =="
apt-get update -qq
apt-get install -y -qq hailo-h10-all
grep -q "dtparam=pciex1_gen=3" /boot/firmware/config.txt \
  || echo "dtparam=pciex1_gen=3" >> /boot/firmware/config.txt

echo "== 2/7 KDE Plasma + Terminator + tmux =="
apt-get install -y -qq kde-plasma-desktop sddm terminator tmux
systemctl disable lightdm 2>/dev/null || true
systemctl enable sddm

echo "== 3/7 Mesa + Vulkan (VideoCore VII, v3dv) =="
apt-get install -y -qq mesa-vulkan-drivers vulkan-tools libgl1-mesa-dri \
  mesa-utils libegl1 libgles2

echo "== 4/7 Wine 10 (arm64 native) + winetricks + Box64 (x86_64) =="
apt-get install -y -qq wine wine64 winetricks box64
systemctl restart systemd-binfmt 2>/dev/null || true

echo "== 5/7 OpenCode (self-repair + fun) =="
if [ ! -x "$HOME/.opencode/bin/opencode" ]; then
  curl -fsSL https://opencode.ai/install | bash
fi
grep -q opencode/bin "$HOME/.profile" 2>/dev/null \
  || echo 'export PATH="$HOME/.opencode/bin:$PATH"' >> "$HOME/.profile"

echo "== 6/7 unimatrix (katakana Matrix rain) =="
curl -fsSL https://raw.githubusercontent.com/will8211/unimatrix/master/unimatrix.py \
  -o /usr/local/bin/unimatrix && chmod +x /usr/local/bin/unimatrix

echo "== 7/7 sddm auto-login (console rig) =="
mkdir -p /etc/sddm.conf.d
cat > /etc/sddm.conf.d/autologin.conf <<EOF
[Autologin]
User=$(id -un)
Session=plasma
EOF

echo "== kernel-upgrade note =="
echo "After any kernel upgrade, the Hailo PCIe driver must be rebuilt:"
echo "  sudo apt install -y dkms linux-headers-rpi-2712"
echo "  sudo ln -sfn /usr/src/hailort-pcie-driver /usr/src/hailo1x_pci-5.1.1"
echo "  sudo cp /usr/src/hailort-pcie-driver/linux/pcie/dkms.conf.in \\"
echo "       /usr/src/hailo1x_pci-5.1.1/dkms.conf"
echo "  sudo sed -i 's/@PCIE_DRIVER_VERSION@/5.1.1/' \\"
echo "       /usr/src/hailo1x_pci-5.1.1/dkms.conf"
echo "  cd /usr/src/hailo1x_pci-5.1.1 && sudo dkms add ."
echo "  sudo dkms build hailo1x_pci/5.1.1 -k \$(uname -r)"
echo "  sudo dkms install hailo1x_pci/5.1.1 -k \$(uname -r)"
echo "  sudo modprobe hailo1x_pci"

echo
echo "reboot to apply (Gen 3 PCIe + sddm + fresh kernel). Verify after boot:"
echo "  ls /dev/hailo0 && hailortcli fw-control identify"
echo "  systemctl is-active sddm mafutani-edge mafutani-hailo-sidecar mafutani-microblock"
echo "  vulkaninfo --summary | grep v3dv; wine --version; box64 --version"
