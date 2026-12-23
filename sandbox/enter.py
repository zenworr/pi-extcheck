"""Runs inside `unshare`: no network, own processes, and a root that contains only the system, Node, Pi,
the extension (read-only) and the work directory. Needs Linux 5.12. Calls the kernel directly, because
starting `mount` for each directory takes longer than all the rest.
"""
import ctypes as C, os, sys

MS_BIND, MS_REC, MS_REMOUNT, MS_RDONLY = 4096, 16384, 32, 1
AT_FDCWD, AT_RECURSIVE, MOUNT_ATTR_RDONLY, MNT_DETACH = -100, 0x8000, 1, 2
MOUNT_SETATTR = 442  # The same number on all architectures. Older C libraries have no function for it.
libc = C.CDLL(None, use_errno=True)
work, copies, *args = sys.argv[1:]
root = work + '/root'


def call(func, *args):
    if func(*(os.fsencode(p) if isinstance(p, str) else p for p in args)):
        err = C.get_errno()
        raise OSError(err, os.strerror(err), str(args))


def mount(source, dest, kind=None, flags=0, opts=None):
    call(libc.mount, source, dest, kind, C.c_ulong(flags), opts)


def bind(path, ro=True):
    to = root + path
    if os.path.isdir(path):
        os.makedirs(to, exist_ok=True)
    else:
        os.makedirs(os.path.dirname(to), exist_ok=True)
        open(to, 'a').close()
    copy = copies + path
    mount(copy if copies and os.path.isfile(copy) else path, to, flags=MS_BIND | MS_REC)
    if ro:  # Adds read-only; keeps all pre-existing restrictions.
        attr = (C.c_uint64 * 4)(MOUNT_ATTR_RDONLY, 0, 0, 0)
        call(libc.syscall, C.c_long(MOUNT_SETATTR), AT_FDCWD, to, AT_RECURSIVE, C.byref(attr), C.c_size_t(C.sizeof(attr)))


os.mkdir(root)
mount('tmpfs', root, 'tmpfs', opts='mode=755')
bind('/usr')
for p in ('/bin', '/sbin', '/lib', '/lib64'):
    if os.path.islink(p):
        os.symlink(os.readlink(p), root + p)
    elif os.path.isdir(p):
        bind(p)
for d in ('/etc', '/dev/pts', '/proc', '/tmp', '/run', '/old'):
    os.makedirs(root + d)
mount('tmpfs', root + '/tmp', 'tmpfs', opts='mode=1777')
with open(root + '/etc/passwd', 'w') as f:
    f.write('check:x:1000:1000::/tmp:/bin/bash\n')
with open(root + '/etc/group', 'w') as f:
    f.write('check:x:1000:\n')
for p in ('/etc/ld.so.cache', '/etc/alternatives'):
    if os.path.exists(p):
        bind(p)
for name in 'null zero random urandom full tty'.split():
    bind('/dev/' + name, False)
mount('devpts', root + '/dev/pts', 'devpts', opts='newinstance,ptmxmode=0666')
os.symlink('pts/ptmx', root + '/dev/ptmx')
os.symlink('/proc/self/fd', root + '/dev/fd')
mount('proc', root + '/proc', 'proc')
readonly = True
for i, p in enumerate(args):
    if p == '--':
        break
    if p == '--rw':
        readonly = False
    else:
        bind(p, readonly)
bind(work + '/box', False)
os.chdir(root)
if os.spawnvp(os.P_WAIT, 'pivot_root', ['pivot_root', '.', 'old']):
    raise RuntimeError('pivot_root failed')
call(libc.umount2, '/old', MNT_DETACH)
os.rmdir('/old')
mount(None, '/', flags=MS_BIND | MS_REMOUNT | MS_RDONLY)
os.chdir(work + '/box')
# Drop the capabilities the setup needed.
os.execvp('unshare', ['unshare', '-U', '--map-user=1000', '--map-group=1000', *args[i + 1:]])
