"""Small, explicit, local-only workspace capability set.

No shell, network, deletion, overwriting, arbitrary paths or hidden files.
Workspace root is chosen by the operator, output path is fixed in advance.
"""
from __future__ import annotations
import os
import re
from pathlib import Path

class WorkspaceError(RuntimeError): pass

TEXT_EXT={".txt",".md",".rst",".py",".js",".ts",".jsx",".tsx",".html",".css",".csv",".json",".yaml",".yml",".toml",".ini"}
OUTPUT_EXT={".txt",".md"}
SENSITIVE=re.compile(r"secret|credential|password|token|(?:api|private)[_-]?key|^id_(rsa|ed25519)|^\.env",re.I)
EXCLUDE={"node_modules","venv","__pycache__","dist","build","site-packages"}
MAX_READ=16000
MAX_SCAN=250
MAX_LIST=80

def allowed_part(part):
    return bool(part and part not in {".",".."} and not part.startswith(".") and part.lower() not in EXCLUDE
                and not SENSITIVE.search(part) and not any(c in part for c in ":\\\x00"))

class Workspace:
    def __init__(self,root,output):
        try:
            self.root=Path(root).expanduser().resolve(strict=True)
        except (OSError,ValueError):raise WorkspaceError("Choose an existing workspace folder.") from None
        if not self.root.is_dir():raise WorkspaceError("Workspace must be a folder.")
        # Avoid accidentally making entire system or home directory available.
        if self.root==Path(self.root.anchor) or self.root==Path.home().resolve():
            raise WorkspaceError("Choose a specific project folder, not your whole disk/home.")
        self.output=self.path(output,output=True)
        if self.output.suffix.lower() not in OUTPUT_EXT:raise WorkspaceError("Output must be a new .md or .txt file.")
        if not self.output.parent.is_dir():raise WorkspaceError("Output folder must already exist.")

    def path(self,relative,*,output=False):
        if not isinstance(relative,str) or len(relative)>300 or not relative:
            raise WorkspaceError("Choose a relative workspace path.")
        path=Path(relative)
        if relative=="." and not output:return self.root
        if path.is_absolute() or path.drive or any(not allowed_part(x) for x in path.parts):
            raise WorkspaceError("Path is outside the permitted workspace or protected.")
        candidate=self.root.joinpath(path)
        # Existing symlink/junction or directory alias is not an approved path.
        for parent in [candidate,*candidate.parents]:
            if parent==self.root:break
            if parent.is_symlink() or (hasattr(parent,"is_junction") and parent.is_junction()):
                raise WorkspaceError("Symlink or junction paths are not supported.")
        resolved=candidate.resolve()
        if not resolved.is_relative_to(self.root):raise WorkspaceError("Path left the workspace.")
        return resolved

    def list_files(self,relative="."):
        directory=self.path(relative)
        if not directory.is_dir():raise WorkspaceError("Not a folder.")
        result=[]
        for child in sorted(directory.iterdir(),key=lambda p:p.name.casefold()):
            if not allowed_part(child.name) or child.is_symlink():continue
            try:
                p=self.path(str(child.relative_to(self.root)))
                if p.is_dir() or (p.is_file() and p.suffix.lower() in TEXT_EXT):
                    result.append({"path":p.relative_to(self.root).as_posix(),"directory":p.is_dir()})
                    if len(result)>=MAX_LIST:break
            except (WorkspaceError,OSError):continue
        return result

    def read_text(self,relative):
        p=self.path(relative)
        if not p.is_file() or p.suffix.lower() not in TEXT_EXT:raise WorkspaceError("Choose an allowed text file.")
        with p.open("rb") as file:raw=file.read(MAX_READ+1)
        if b"\0" in raw:raise WorkspaceError("Binary file refused.")
        try: return {"path":p.relative_to(self.root).as_posix(),"text":raw[:MAX_READ].decode("utf-8","replace"),"truncated":len(raw)>MAX_READ}
        except UnicodeError:raise WorkspaceError("Text file could not be read.") from None

    def search_text(self,query):
        if not isinstance(query,str) or not query.strip() or len(query)>100:raise WorkspaceError("Enter a literal query up to 100 characters.")
        found=[];count=0
        for directory,dirs,files in os.walk(self.root,followlinks=False):
            dirs[:]=sorted([x for x in dirs if allowed_part(x) and not (Path(directory)/x).is_symlink() and not (hasattr(Path(directory)/x,"is_junction") and (Path(directory)/x).is_junction())])
            for name in sorted(files):
                if count>=MAX_SCAN or len(found)>=40:return found
                count+=1
                if not allowed_part(name) or Path(name).suffix.lower() not in TEXT_EXT:continue
                p=Path(directory)/name
                try: data=self.read_text(str(p.relative_to(self.root)))
                except (WorkspaceError,OSError):continue
                for n,line in enumerate(data["text"].splitlines(),1):
                    if query.casefold() in line.casefold():
                        found.append({"path":data["path"],"line":n,"text":line[:320]})
                        if len(found)>=40:return found
        return found

    def write_draft(self,relative,text):
        p=self.path(relative,output=True)
        if p!=self.output:raise WorkspaceError("Only the operator-selected output path may be written.")
        if not isinstance(text,str) or not text.strip() or len(text.encode("utf-8"))>MAX_READ:
            raise WorkspaceError("Draft is empty or exceeds the output limit.")
        try:
            with p.open("x",encoding="utf-8") as file:file.write(text)
        except FileExistsError:raise WorkspaceError("Output already exists; refusing to overwrite.") from None
        return {"path":p.relative_to(self.root).as_posix(),"written":True}
