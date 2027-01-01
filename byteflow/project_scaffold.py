"""Bounded review and creation of an explicitly selected empty local project."""
from __future__ import annotations
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat

from .code_review import (CodeProject, SOURCE_EXT, MAX_BYTES, WIN_RESERVED,
                          _guard_text, _identity, _is_link, digest)
from .workspace_tools import WorkspaceError, allowed_part

MAX_FILES = 24
MAX_TOTAL = 256 * 1024
MAX_DIRS = 32
SCAFFOLD_EXT = SOURCE_EXT | {".xml", ".gradle", ".kts", ".properties"}


@dataclass(frozen=True)
class NewSource:
    path: str
    text: str
    sha256: str


@dataclass(frozen=True)
class ScaffoldReview:
    root: str
    root_identity: tuple[int, int]
    files: tuple[NewSource, ...]
    approval_sha256: str


def _parts(path):
    if not isinstance(path, str) or not path or len(path)>240:
        raise WorkspaceError("Select a bounded relative source path.")
    parts = path.split("/")
    if len(parts)>6 or any(not allowed_part(part) or part.rstrip(". ") != part
            or WIN_RESERVED.match(part) or any(ord(c)<32 or c in '<>:"|?*' for c in part)
            for part in parts):
        raise WorkspaceError("Protected or invalid scaffold path.")
    if PurePosixPath(path).suffix.lower() not in SCAFFOLD_EXT:
        raise WorkspaceError("Unsupported new-file extension.")
    return parts


class NewProject:
    def __init__(self, root):
        self.scope = CodeProject(root)
        self.root = self.scope.root
        self.root_identity = self.scope._root_id
        self._require_empty()

    def _require_empty(self):
        info = self.root.lstat()
        if _is_link(info) or _identity(info) != self.root_identity:
            raise WorkspaceError("Selected project directory changed.")
        if any(self.root.iterdir()):
            raise WorkspaceError("Scaffold requires an explicitly selected empty folder.")

    @staticmethod
    def _check_manifest(items):
        if not 1<=len(items)<=MAX_FILES:
            raise WorkspaceError("Choose 1–24 new source files.")
        all_files = set()
        all_dirs = set()
        spellings = {}
        total = 0
        for item in items:
            if not isinstance(item,NewSource) or not isinstance(item.text,str):
                raise WorkspaceError("Invalid source file proposal.")
            parts = _parts(item.path)
            raw = item.text.encode("utf-8")
            _guard_text(raw)
            if digest(raw) != item.sha256:
                raise WorkspaceError("New source file differs from its reviewed hash.")
            total += len(raw)
            full = item.path.casefold()
            if full in all_files:
                raise WorkspaceError("Duplicate or case-colliding file paths.")
            all_files.add(full)
            for n in range(1,len(parts)+1):
                original = "/".join(parts[:n])
                folded = original.casefold()
                if folded in spellings and spellings[folded]!=original:
                    raise WorkspaceError("Case-colliding project paths.")
                spellings[folded]=original
                if n<len(parts):
                    all_dirs.add(original.casefold())
        if all_files & all_dirs:
            raise WorkspaceError("File and folder paths collide.")
        if len(all_dirs)>MAX_DIRS or total>MAX_TOTAL:
            raise WorkspaceError("Project exceeds scaffold limits.")

    def _approval(self,files):
        return digest(json.dumps([str(self.root),self.root_identity,[(f.path,f.sha256) for f in files]],
                                 ensure_ascii=False,separators=(",",":")).encode("utf-8"))

    def propose(self,files: dict[str,str]) -> ScaffoldReview:
        self._require_empty()
        if not isinstance(files,dict) or not all(isinstance(p,str) and isinstance(t,str) for p,t in files.items()):
            raise WorkspaceError("Provide a mapping from relative source path to text.")
        items=tuple(NewSource(path,text,digest(text.encode("utf-8"))) for path,text in sorted(files.items()))
        self._check_manifest(items)
        return ScaffoldReview(str(self.root),self.root_identity,items,self._approval(items))

    def _parent(self,parts,created,root_fd):
        current=self.root
        fd=os.dup(root_fd) if root_fd is not None else None
        try:
            for index,part in enumerate(parts):
                relative="/".join(parts[:index+1])
                current=current/part
                if relative not in created:
                    if fd is None:
                        current.mkdir()
                    else:
                        os.mkdir(part,dir_fd=fd)
                if fd is not None:
                    child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
                    os.close(fd)
                    fd=child
                    info=os.fstat(fd)
                else:
                    info=current.lstat()
                if _is_link(info) or not stat.S_ISDIR(info.st_mode):
                    raise WorkspaceError("Scaffold parent path changed.")
                if relative in created and created[relative]!=_identity(info):
                    raise WorkspaceError("Scaffold directory identity changed.")
                created[relative]=_identity(info)
            return current,fd
        except BaseException:
            if fd is not None:
                os.close(fd)
            raise

    def apply(self,review: ScaffoldReview,approved_sha256: str):
        if (not isinstance(review,ScaffoldReview) or review.root!=str(self.root)
                or review.root_identity!=self.root_identity):
            raise WorkspaceError("Review belongs to a different selected folder.")
        self._check_manifest(review.files)
        expected=self._approval(review.files)
        if approved_sha256!=expected or review.approval_sha256!=expected:
            raise WorkspaceError("Approval must match the exact scaffold review hash.")
        self._require_empty()
        created={}; verified=[]; root_fd=None
        try:
            if os.name=="posix" and hasattr(os,"O_DIRECTORY") and hasattr(os,"O_NOFOLLOW"):
                root_fd=os.open(self.root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
                if _identity(os.fstat(root_fd))!=self.root_identity:
                    raise WorkspaceError("Selected directory changed.")
            for item in review.files:
                parts=_parts(item.path)
                parent,fd=self._parent(parts[:-1],created,root_fd)
                try:
                    flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,"O_BINARY",0)|getattr(os,"O_NOFOLLOW",0)
                    out=os.open(parts[-1],flags,0o600,dir_fd=fd) if fd is not None else os.open(parent/parts[-1],flags,0o600)
                    with os.fdopen(out,"wb") as handle:
                        handle.write(item.text.encode("utf-8"))
                        handle.flush()
                        os.fsync(handle.fileno())
                    flags=os.O_RDONLY|getattr(os,"O_BINARY",0)|getattr(os,"O_NOFOLLOW",0)
                    inp=os.open(parts[-1],flags,dir_fd=fd) if fd is not None else os.open(parent/parts[-1],flags)
                    with os.fdopen(inp,"rb") as handle:
                        actual=handle.read(MAX_BYTES+1)
                    if actual!=item.text.encode("utf-8"):
                        raise WorkspaceError("New file read-back differs.")
                    verified.append({"path":item.path,"sha256":digest(actual)})
                finally:
                    if fd is not None:os.close(fd)
            # Reopen all created paths from the chosen root, checking structure and hashes.
            if _identity(self.root.lstat())!=self.root_identity:
                raise WorkspaceError("Selected root changed during creation.")
            actual_paths=set()
            for directory,dirs,files in os.walk(self.root,followlinks=False):
                for child in dirs+files:
                    p=Path(directory)/child
                    if _is_link(p.lstat()):
                        raise WorkspaceError("Unexpected link in created project.")
                    actual_paths.add(p.relative_to(self.root).as_posix())
            if actual_paths != set(created)|{f.path for f in review.files}:
                raise WorkspaceError("Unexpected project entries appeared during creation.")
            for item in review.files:
                path=self.root.joinpath(*_parts(item.path))
                with path.open("rb") as handle:
                    actual=handle.read(MAX_BYTES+1)
                if actual!=item.text.encode("utf-8"):
                    raise WorkspaceError("Final source read-back differs.")
            return {"ok":True,"verified":True,"files":verified}
        except (OSError, WorkspaceError) as error:
            # No destructive rollback and no automatic replay: another actor might
            # have modified a file. Retain the state for explicit human inspection.
            raise WorkspaceError(f"Scaffold stopped; {len(verified)} file(s) verified before failure. Inspect folder before retrying. {error}") from None
        finally:
            if root_fd is not None:
                os.close(root_fd)


def main(argv=None):
    """Review a local JSON mapping of relative file names to exact source strings."""
    import argparse
    from .code_review import _display_safe
    parser=argparse.ArgumentParser(description="Review and create a new bounded source-only project.")
    parser.add_argument("project",help="Existing empty project directory")
    parser.add_argument("manifest",help="Explicitly selected JSON mapping of source paths to text")
    args=parser.parse_args(argv)
    try:
        scope=NewProject(args.project)
        with Path(args.manifest).open("rb") as handle:
            raw=handle.read(2*MAX_TOTAL+1)
        if len(raw)>2*MAX_TOTAL:
            raise WorkspaceError("Manifest too large.")
        def no_duplicate_pairs(pairs):
            result={}
            for key,value in pairs:
                if key in result:
                    raise WorkspaceError("Duplicate manifest key.")
                result[key]=value
            return result
        review=scope.propose(json.loads(raw,object_pairs_hook=no_duplicate_pairs))
        for item in review.files:
            print("New file:",_display_safe(item.path),item.sha256)
            print(_display_safe(item.text))
        print("Review SHA-256:",review.approval_sha256)
        approval=input("Enter exact review SHA-256 to approve, or press Enter to cancel: ").strip()
        if not approval:
            print("Cancelled. No project files created.")
            return 0
        print(json.dumps(scope.apply(review,approval),indent=2))
        return 0
    except (WorkspaceError,OSError,ValueError,EOFError,KeyboardInterrupt) as error:
        print("Scaffold stopped:",_display_safe(str(error)))
        return 1


if __name__=="__main__":
    raise SystemExit(main())
