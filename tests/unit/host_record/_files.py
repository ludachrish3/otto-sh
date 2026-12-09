"""The file model: nodes with an owner, a group, a mode, a link target and bytes.

Every operation is checked as a POSIX kernel would for the user asking:
search permission on each directory on the way, write permission on the
directory a name is added to or taken from, read or write on the file. Root
is denied nothing by permission bits (``fs.protected_regular`` binds root too).
A denial raises :class:`DeniedError` and changes nothing; a name that is not
there raises :class:`MissingError`; the other refusals have their own error,
as the kernel's errno does (:class:`IsDirectoryError`, :class:`ExistsError`,
:class:`NotEmptyError`, :class:`NotDirectoryError`, :class:`InvalidError`).
"""

import posixpath
from dataclasses import dataclass, field

READ, WRITE, SEARCH = 4, 2, 1


class UnmodelledError(Exception):
    """A file operation the model does not implement (following a symbolic link): never an
    answer of the host's. No caller catches it, so the double's guard records it as a fault."""


class DeniedError(Exception):
    """The user may not do this to this path."""


class MissingError(Exception):
    """No such file or directory."""


class IsDirectoryError(Exception):
    """EISDIR: a write onto a directory, or a file renamed onto one."""


class ExistsError(Exception):
    """EEXIST: ``mkdir`` on a path that is already there."""


class NotEmptyError(Exception):
    """ENOTEMPTY: a directory renamed onto a directory that holds entries."""


class NotDirectoryError(Exception):
    """ENOTDIR: a directory renamed onto a file."""


class InvalidError(Exception):
    """EINVAL: a directory moved into its own subtree."""


class NotPermittedError(Exception):
    """EPERM: the sticky rule refuses removing or replacing another user's entry
    (``rm`` says "Operation not permitted", not "Permission denied")."""


@dataclass(frozen=True)
class Who:
    """The user an operation is checked as."""

    uid: int
    gid: int


ROOT = Who(0, 0)


@dataclass
class Node:
    """One file, directory or symbolic link."""

    kind: str
    """``"f"``, ``"d"`` or ``"l"``."""
    uid: int
    gid: int
    mode: int
    data: bytes = b""
    target: str = ""


PROTECTED_REGULAR_VALUES = (0, 1, 2)


@dataclass
class Files:
    """A tree of nodes keyed by normalised absolute path."""

    nodes: dict[str, Node] = field(default_factory=dict)
    protected_regular: int = 2
    """``fs.protected_regular``, set from the world's (:attr:`World.protected_regular`), which
    decides it. proc_sys_fs(5), "/proc/sys/fs/protected_regular (since Linux 4.19)": 0,
    writing to regular files is unrestricted; 1, an ``O_CREAT`` open(2) of a regular file the
    caller does not own in a world-writable sticky directory is refused unless the file is
    owned by the directory's owner; 2, as 1 and also in group-writable sticky directories.
    Root is bound too and the refusal is EACCES: neither is in proc_sys_fs(5); from the
    kernel's ``may_create_in_sticky``, as recollection, answer not verified."""

    def __post_init__(self) -> None:
        if self.protected_regular not in PROTECTED_REGULAR_VALUES:
            raise ValueError(f"protected_regular {self.protected_regular!r} is not 0, 1 or 2")
        self.nodes.setdefault("/", Node("d", 0, 0, 0o755))

    def may(self, who: Who, path: str, bit: int) -> bool:
        """Whether *who* has *bit* (:data:`READ`, :data:`WRITE`, :data:`SEARCH`) on *path*.

        Search on the way is checked first: a directory above that *who* may
        not search raises :class:`DeniedError`, a missing one :class:`MissingError`.
        """
        return self._allowed(who, self._node(who, path)[1], bit)

    def listdir(self, who: Who, path: str) -> list[str]:
        """The names in the directory *path*, sorted: read on it (names need no search), search
        above."""
        path, node = self._node(who, path)
        if node.kind != "d":
            raise NotDirectoryError(path)
        if not self._allowed(who, node, READ):
            raise DeniedError(path)
        prefix = path.rstrip("/") + "/"
        return sorted(
            key[len(prefix) :]
            for key in self.nodes
            if key != path and key.startswith(prefix) and "/" not in key[len(prefix) :]
        )

    def add(self, path: str, kind: str, uid: int, gid: int, mode: int, data: bytes = b"") -> None:
        """Place a node as the world's builder declares it, unchecked."""
        self.nodes[_norm(path)] = Node(kind, uid, gid, mode, data)

    def _allowed(self, who: Who, node: Node, bit: int) -> bool:
        if who.uid == 0:
            # Root passes every check but execute on a file with no execute bit at all
            # (capabilities(7), CAP_DAC_OVERRIDE).
            if bit == SEARCH and node.kind == "f":
                return bool(node.mode & 0o111)
            return True
        if who.uid == node.uid:
            shift = 6
        elif who.gid == node.gid:
            shift = 3
        else:
            shift = 0
        return bool((node.mode >> shift) & bit)

    def _walk(self, who: Who, path: str) -> str:
        """*path* normalised, after checking search permission on every directory above it."""
        path = _norm(path)
        current = ""
        for part in path.split("/")[1:-1]:
            current += "/" + part
            node = self.nodes.get(current)
            if node is None:
                raise MissingError(current)
            if node.kind == "l":
                raise UnmodelledError(f"{current}: a path through a symbolic link")
            if node.kind != "d":
                raise NotDirectoryError(current)
            if not self._allowed(who, node, SEARCH):
                raise DeniedError(current)
        return path

    def _node(self, who: Who, path: str) -> tuple[str, Node]:
        path = self._walk(who, path)
        node = self.nodes.get(path)
        if node is None:
            raise MissingError(path)
        return path, node

    def _parent_writable(self, who: Who, path: str) -> None:
        parent = self.nodes.get(posixpath.dirname(path))
        if parent is None or parent.kind != "d":
            raise MissingError(posixpath.dirname(path))
        if not (self._allowed(who, parent, WRITE) and self._allowed(who, parent, SEARCH)):
            raise DeniedError(posixpath.dirname(path))

    def stat(self, who: Who, path: str) -> Node:
        """The node at *path*, as *who* may see it (search on the way)."""
        return self._node(who, path)[1]

    def read(self, who: Who, path: str) -> bytes:
        """The bytes of the file at *path*."""
        path, node = self._node(who, path)
        if node.kind == "d":
            raise IsDirectoryError(path)
        if node.kind == "l":
            raise UnmodelledError(f"{path}: a read through a symbolic link")
        if node.kind != "f":
            raise MissingError(path)
        if not self._allowed(who, node, READ):
            raise DeniedError(path)
        return node.data

    def write(self, who: Who, path: str, data: bytes, *, creat: bool, umask: int = 0o022) -> None:
        """Write *data* to *path*: an existing file keeps its owner and mode.

        *creat*, which every caller states, says the write is an ``O_CREAT`` open (a
        shell's ``>``, scp's sink, an sftp put), to which ``fs.protected_regular``
        applies; GNU ``cp`` opens an existing destination without it.
        """
        path = self._walk(who, path)
        node = self.nodes.get(path)
        if node is not None:
            if node.kind == "d":
                raise IsDirectoryError(path)
            if node.kind == "l":
                raise UnmodelledError(f"{path}: a write through a symbolic link")
            if node.kind != "f":
                raise DeniedError(path)
            if creat and self._protected(who, path, node):
                raise DeniedError(path)
            if not self._allowed(who, node, WRITE):
                raise DeniedError(path)
            node.data = data
            return
        self._parent_writable(who, path)
        self.nodes[path] = Node("f", who.uid, who.gid, 0o666 & ~umask, data)

    def mkdir(self, who: Who, path: str, mode: int, *, umask: int = 0o022) -> None:
        """Make the directory *path*."""
        path = self._walk(who, path)
        if path in self.nodes:
            raise ExistsError(path)  # mkdir(2) answers EEXIST before any permission
        self._parent_writable(who, path)
        self.nodes[path] = Node("d", who.uid, who.gid, mode & ~umask)

    def _protected(self, who: Who, path: str, node: Node) -> bool:
        """Whether ``fs.protected_regular`` refuses an O_CREAT open of the regular *node*."""
        parent = self.nodes[posixpath.dirname(path)]
        if self.protected_regular == 0 or not parent.mode & 0o1000:
            return False
        writable = 0o002 if self.protected_regular == 1 else 0o022
        if not parent.mode & writable:
            return False
        return node.uid not in (who.uid, parent.uid)

    def _sticky_refuses(self, who: Who, path: str, node: Node) -> bool:
        """The sticky rule: in a sticky directory only the entry's owner, the directory's
        owner or root may remove or replace the entry."""
        parent = self.nodes[posixpath.dirname(path)]
        return bool(parent.mode & 0o1000) and who.uid not in (0, node.uid, parent.uid)

    def _children(self, path: str) -> list[str]:
        return [key for key in self.nodes if key.startswith(path + "/")]

    def unlink(self, who: Who, path: str) -> None:
        """Remove the file or empty directory at *path*."""
        path, node = self._node(who, path)
        self._parent_writable(who, path)
        if self._sticky_refuses(who, path, node):
            raise NotPermittedError(path)
        if node.kind == "d" and self._children(path):
            raise NotEmptyError(path)
        del self.nodes[path]

    def rename(self, who: Who, source: str, dest: str) -> None:
        """Move *source* onto *dest*, as rename(2): the moved node keeps its owner.

        A file at *dest* is replaced; an empty directory is replaced by a
        directory. A file onto a directory is EISDIR, a directory onto a file
        ENOTDIR, onto a directory with entries ENOTEMPTY, into its own subtree
        EINVAL. In a sticky directory the sticky rule applies to the source
        and to a replaced destination.
        """
        source, node = self._node(who, source)
        dest = self._walk(who, dest)
        if dest == source:
            return
        if dest.startswith(source + "/"):
            raise InvalidError(dest)  # rename(2) checks this before any permission
        self._parent_writable(who, source)
        self._parent_writable(who, dest)
        if self._sticky_refuses(who, source, node):
            raise NotPermittedError(source)
        there = self.nodes.get(dest)
        if there is not None:
            if there.kind == "d" and node.kind != "d":
                raise IsDirectoryError(dest)
            if there.kind != "d" and node.kind == "d":
                raise NotDirectoryError(dest)
            if there.kind == "d" and self._children(dest):
                raise NotEmptyError(dest)
            if self._sticky_refuses(who, dest, there):
                raise NotPermittedError(dest)
        if node.kind == "d":
            moved = {key: self.nodes.pop(key) for key in self._children(source)}
            for key, child in moved.items():
                self.nodes[dest + key[len(source) :]] = child
        del self.nodes[source]
        self.nodes[dest] = node

    def chown(self, who: Who, path: str, uid: int, gid: int) -> None:
        """Change the owner of *path*: root only."""
        path, node = self._node(who, path)
        if who.uid != 0:
            raise DeniedError(path)
        node.uid, node.gid = uid, gid

    def chmod(self, who: Who, path: str, mode: int) -> None:
        """Change the mode of *path*: its owner or root."""
        path, node = self._node(who, path)
        if who.uid not in (0, node.uid):
            raise DeniedError(path)
        node.mode = mode


def _norm(path: str) -> str:
    if not path.startswith("/"):
        raise MissingError(path)
    return posixpath.normpath(path).replace("//", "/")
