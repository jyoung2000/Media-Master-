"""What a folder's filesystem can do for mediaMaster, seen from inside the container.

    docker exec -i -u 1000:1000 mediamaster python - /data < tools/docker/fs_probe.py

Makes one temporary folder ``.mediamaster-probe-<pid>`` inside the given folder, creates two
tiny files in it, tries a hard link and a rename that refuses to replace, then removes only
what it made. Never opens, moves or changes any other file. Prints one line.
"""

import ctypes
import errno
import os
import sys

root = sys.argv[1] if len(sys.argv) > 1 else "/data"
d = os.path.join(root, ".mediamaster-probe-%d" % os.getpid())
made: list[str] = []
facts: list[str] = []
try:
    os.mkdir(d)
    a, b, c = os.path.join(d, "a"), os.path.join(d, "b"), os.path.join(d, "c")
    for p, data in ((a, b"x"), (b, b"y")):
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        made.append(p)
        os.write(fd, data)
        os.close(fd)
    try:
        os.link(a, c)
        made.append(c)
        facts.append("hard links yes")
    except OSError as e:
        facts.append("hard links NO (%s)" % e.strerror)
    try:
        fn = ctypes.CDLL(None, use_errno=True).renameat2
        rc = fn(-100, os.fsencode(a), -100, os.fsencode(b), 1)  # RENAME_NOREPLACE
        err = ctypes.get_errno()
        if rc == 0:
            facts.append("safe rename REPLACED a file")
            made.remove(a)
        elif err == errno.EEXIST:
            facts.append("safe rename yes")
        else:
            facts.append("safe rename not supported (errno %d)" % err)
    except (AttributeError, OSError) as e:
        facts.append("safe rename not available (%s)" % e)
    facts.append("case-insensitive names" if os.path.exists(os.path.join(d, "A")) else "case-sensitive names")
except OSError as e:
    facts.append("could not write a test folder (%s)" % e)
finally:
    for p in made:
        try:
            os.unlink(p)
        except OSError:
            pass
    try:
        os.rmdir(d)
    except OSError:
        pass
print("%s in the container: %s" % (root, ", ".join(facts)))
