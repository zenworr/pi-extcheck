#!/bin/bash
# Runs inside `unshare -Urmnpf`: no network, own processes, and a root that contains only
# the system, Node, Pi, the extension (read-only) and the work directory.
set -euo pipefail
work=$1; shift
new=$work/root
mkdir -p "$new"
mount -t tmpfs -o mode=755 tmpfs "$new"
bind() { # bind PATH ro|rw
  local to=$new$1
  if [ -d "$1" ]; then mkdir -p "$to"; else mkdir -p "$(dirname "$to")"; : > "$to"; fi
  mount --rbind "$1" "$to"
  # A read-only remount must keep the flags the mount already has.
  if [ "$2" = ro ]; then
    local flags; flags=$(findmnt -no OPTIONS -T "$1" | tr , '\n' | grep -xE 'nosuid|nodev|noexec|noatime|nodiratime|relatime' | paste -sd, || true)
    mount -o "remount,bind,ro${flags:+,$flags}" "$to"
  fi
}
bind /usr ro
for p in /bin /sbin /lib /lib64; do
  if [ -L "$p" ]; then ln -s "$(readlink "$p")" "$new$p"; elif [ -d "$p" ]; then bind "$p" ro; fi
done
mkdir -p "$new"/{etc,dev/pts,proc,tmp,run}
echo 'check:x:1000:1000::/tmp:/bin/bash' > "$new/etc/passwd"
echo 'check:x:1000:' > "$new/etc/group"
for p in /etc/ld.so.cache /etc/alternatives; do if [ -e "$p" ]; then bind "$p" ro; fi; done
for p in null zero random urandom full tty; do bind "/dev/$p" rw; done
mount -t devpts -o newinstance,ptmxmode=0666 devpts "$new/dev/pts"
ln -s pts/ptmx "$new/dev/ptmx"
ln -s /proc/self/fd "$new/dev/fd"
mount -t proc proc "$new/proc"
mode=ro
while [ "$1" != -- ]; do
  if [ "$1" = --rw ]; then mode=rw; else bind "$1" $mode; fi
  shift
done
shift
mkdir -p "$new$work/box"
mount --bind "$work/box" "$new$work/box"
cd "$new"
mkdir old
pivot_root . old
umount -l /old
rmdir /old
mount -o remount,ro / 2>/dev/null || true
cd "$work/box"
# Drop the capabilities the setup needed.
exec unshare -U --map-user=1000 --map-group=1000 "$@"
