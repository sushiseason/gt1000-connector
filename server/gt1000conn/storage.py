"""Files the program keeps: backups and a small log, all inside its data folder.

- Folder permissions 700 (only your Mac user can open it), files 600.
- Every file is written to a temporary name first, then renamed, so a crash
  never leaves a half-written backup.
- The log is capped at 1 MB, with one older copy kept.
"""
import json
import os
import re
import time

LOG_LIMIT = 1024 * 1024
NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)     # never write through a link
BACKUP_ID = re.compile(r"^[0-9]{8}-[0-9]{6}(-[0-9]{1,3})?\Z")
SAVE_FILE = re.compile(r"^before-(save|restore)-U[0-9]{3}-[0-9]{8}-[0-9]{6}(-[0-9]{1,3})?\.json\Z")


class Storage(object):
    def __init__(self, root):
        self.root = os.path.abspath(root)
        self.backups = os.path.join(self.root, "backups")
        self.logs = os.path.join(self.root, "logs")
        for d in (self.root, self.backups, self.logs):
            os.makedirs(d, exist_ok=True)
            try:
                os.chmod(d, 0o700)
            except OSError:
                pass

    # ------------------------------------------------------------- writing
    def write_json(self, path, obj):
        path = os.path.abspath(path)
        if not path.startswith(self.root + os.sep):
            raise ValueError("refusing to write outside the data folder")
        # A folder inside the data folder that is really a link to somewhere else doesn't count.
        real_root = os.path.realpath(self.root)
        real_dir = os.path.realpath(os.path.dirname(path))
        if real_dir != real_root and not real_dir.startswith(real_root + os.sep):
            raise ValueError("refusing to write outside the data folder")
        tmp = path + ".tmp"
        try:
            os.unlink(tmp)           # left over from a crash (or a link someone put there)
        except FileNotFoundError:
            pass
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(obj, f, indent=1, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        os.replace(tmp, path)

    def new_backup_id(self):
        base = time.strftime("%Y%m%d-%H%M%S")
        bid, n = base, 1
        while os.path.exists(os.path.join(self.backups, bid)):
            n += 1
            if n > 999:
                raise RuntimeError("too many backups this second")
            bid = "%s-%d" % (base, n)
        os.makedirs(os.path.join(self.backups, bid), mode=0o700)
        return bid

    def backup_dir(self, bid):
        if not isinstance(bid, str) or not BACKUP_ID.match(bid):
            raise ValueError("That isn't a backup name this program made.")
        d = os.path.join(self.backups, bid)
        if not os.path.isdir(d) or os.path.islink(d):
            raise ValueError("No backup with that name.")
        return d

    def find_backup(self, name):
        """A full backup's folder -> (path, True); a before-save/restore file -> (path, False)."""
        if isinstance(name, str) and BACKUP_ID.match(name):
            return self.backup_dir(name), True
        if isinstance(name, str) and SAVE_FILE.match(name):
            path = os.path.join(self.backups, name)
            if os.path.isfile(path) and not os.path.islink(path):
                return path, False
        raise ValueError("No backup with that name. Backups are in the GT1000-MCP folder > data > backups.")

    def save_backup_path(self, kind, slot_label):
        if kind not in ("save", "restore"):
            raise ValueError("bad backup kind")
        base = time.strftime("%Y%m%d-%H%M%S")
        name = "before-%s-%s-%s.json" % (kind, slot_label, base)
        n = 1
        while os.path.exists(os.path.join(self.backups, name)):
            n += 1
            if n > 999:
                raise RuntimeError("too many saves this second")
            name = "before-%s-%s-%s-%d.json" % (kind, slot_label, base, n)
        if not SAVE_FILE.match(name):
            raise ValueError("bad backup file name")
        return os.path.join(self.backups, name)

    def stored_edit_path(self):
        """File that keeps the old values before gt_set_stored_parameter changes saved patches."""
        base = time.strftime("%Y%m%d-%H%M%S")
        name = "before-edit-%s.json" % base
        n = 1
        while os.path.exists(os.path.join(self.backups, name)):
            n += 1
            if n > 999:
                raise RuntimeError("too many edits this second")
            name = "before-edit-%s-%d.json" % (base, n)
        return os.path.join(self.backups, name)

    # ----------------------------------------------------------------- log
    def log(self, *parts):
        line = time.strftime("%Y-%m-%d %H:%M:%S ") + " ".join(_clean(p) for p in parts) + "\n"
        path = os.path.join(self.logs, "gt1000-mcp.log")
        try:
            if os.path.islink(self.logs):
                return
            if os.path.exists(path) and os.path.getsize(path) > LOG_LIMIT:
                os.replace(path, path + ".1")
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | NOFOLLOW, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as f:
                f.write(line)
        except OSError:
            pass


def _clean(p):
    s = str(p)
    s = "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in s)
    return s[:300]
