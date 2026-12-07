import subprocess
from pathlib import Path

from nod.domain.errors import GitError

GIT_MISSING = (
    "git is not on PATH, and nod needs it to find the repository and its .nod/nod.db. Install git, or set NOD_DB "
    "to the database file: every command but init and import then runs without git."
)


def run_git(*args: str, cwd: Path) -> subprocess.CompletedProcess:
    """Every git call nod makes, output captured. No git on PATH is a GitError that says so, not a FileNotFoundError."""
    try:
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    except FileNotFoundError:
        raise GitError(GIT_MISSING) from None


class GitService:
    def __init__(self, root: Path):
        self.root = root

    def is_repository(self) -> bool:
        return self.top_level() is not None

    def top_level(self) -> Path | None:
        """The root of the checkout this folder is in; None outside a repository."""
        result = run_git("rev-parse", "--show-toplevel", cwd=self.root)
        return Path(result.stdout.strip()) if result.returncode == 0 else None

    def current_branch(self) -> str:
        result = run_git("branch", "--show-current", cwd=self.root)
        if result.returncode != 0:
            raise GitError(result.stderr.strip() or "Unable to determine Git branch.")
        return result.stdout.strip()

    def branch_exists(self, name: str) -> bool:
        return run_git("show-ref", "--verify", "--quiet", f"refs/heads/{name}", cwd=self.root).returncode == 0

    def create_branch(self, name: str, checkout: bool = True) -> None:
        result = run_git(*(["switch", "-c", name] if checkout else ["branch", name]), cwd=self.root)
        if result.returncode != 0:
            raise GitError(result.stderr.strip() or "Unable to create Git branch.")
