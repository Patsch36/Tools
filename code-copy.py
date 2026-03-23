import os
import sys
import shutil
import fnmatch
import argparse
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, BarColumn, TaskProgressColumn, TextColumn
from rich.table import Table
from rich.markup import escape
from rich import box

console = Console(legacy_windows=False)

# Ensure stdout/stderr use UTF-8 on Windows (avoids CP1252 encode errors
# when printing filenames that contain non-latin characters).
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass

# ---------------------------------------------------------------------------
# Language configuration
# ---------------------------------------------------------------------------

LANGUAGES = {
    "Python": {
        "indicators": [
            "requirements.txt", "setup.py", "pyproject.toml",
            "Pipfile", "setup.cfg", "tox.ini",
        ],
        "indicator_globs": [],
        "exclusions": [
            "__pycache__", ".venv", "venv", "env", ".env",
            "*.pyc", "*.pyo", "*.pyd",
            "dist", "build", "*.egg-info", "*.eggs",
            ".pytest_cache", ".mypy_cache", ".ruff_cache",
            ".tox", ".nox", "htmlcov",
        ],
    },
    "Node.js / TypeScript": {
        "indicators": ["package.json"],
        "indicator_globs": [],
        "exclusions": [
            "node_modules", ".npm", ".yarn",
            "dist", "build", "out",
            ".next", ".nuxt", ".svelte-kit",
            "coverage", ".turbo", ".parcel-cache",
            ".cache", ".eslintcache", ".stylelintcache",
            "*.tsbuildinfo",
        ],
    },
    "Java / Kotlin": {
        "indicators": ["pom.xml", "build.gradle", "build.gradle.kts", "gradlew", "gradlew.bat"],
        "indicator_globs": [],
        "exclusions": [
            "target", ".gradle", "build", "out",
            "*.class", "*.jar", "*.war", "*.ear",
        ],
    },
    "C / C++": {
        "indicators": ["CMakeLists.txt", "Makefile", "configure.ac", "configure"],
        "indicator_globs": [],
        "exclusions": [
            "build", "cmake-build-debug", "cmake-build-release",
            "cmake-build-*", "CMakeFiles",
            "*.o", "*.obj", "*.a", "*.so", "*.dll", "*.exe",
            "*.out", "CMakeCache.txt", "compile_commands.json",
        ],
    },
    "Rust": {
        "indicators": ["Cargo.toml"],
        "indicator_globs": [],
        "exclusions": ["target"],
    },
    ".NET / C#": {
        "indicators": [],
        "indicator_globs": ["*.csproj", "*.sln", "*.fsproj", "*.vbproj"],
        "exclusions": [
            "bin", "obj", ".vs",
            "*.user", "*.suo", "TestResults",
        ],
    },
    "Go": {
        "indicators": ["go.mod"],
        "indicator_globs": [],
        "exclusions": ["__debug_bin", "__debug_bin*"],
    },
    "Ruby": {
        "indicators": ["Gemfile", ".ruby-version"],
        "indicator_globs": [],
        "exclusions": [".bundle", os.path.join("vendor", "bundle")],
    },
    "PHP": {
        "indicators": ["composer.json"],
        "indicator_globs": [],
        "exclusions": ["vendor"],
    },
}

# ---------------------------------------------------------------------------
# Universal exclusions — always applied regardless of detected language
# ---------------------------------------------------------------------------

UNIVERSAL_EXCLUSIONS = [
    # Version control internals
    ".git", ".hg", ".svn",
    # IDE metadata
    ".idea", "*.iml",
    # OS junk
    ".DS_Store", "Thumbs.db", "desktop.ini",
]

# ---------------------------------------------------------------------------
# Language detection
# ---------------------------------------------------------------------------

def detect_languages(src_path: str) -> list[str]:
    """
    Walk the entire source tree to find language indicator files.
    Skips directories that are universal exclusions or language artifact dirs
    so the scan stays fast even on large trees.
    """
    detected = set()
    # All artifact folder names (non-glob) across every language — used to
    # prune the scan walk so we don't descend into node_modules etc.
    all_artifact_dirs: set[str] = set(UNIVERSAL_EXCLUSIONS)
    for cfg in LANGUAGES.values():
        for pattern in cfg["exclusions"]:
            if "*" not in pattern and os.sep not in pattern:
                all_artifact_dirs.add(pattern)

    for root, dirs, files in os.walk(src_path, topdown=True):
        entries = set(files) | set(dirs)
        for lang, cfg in LANGUAGES.items():
            if lang in detected:
                continue
            for indicator in cfg["indicators"]:
                if indicator in entries:
                    detected.add(lang)
                    break
            if lang not in detected:
                for pattern in cfg.get("indicator_globs", []):
                    if any(fnmatch.fnmatch(e, pattern) for e in entries):
                        detected.add(lang)
                        break
        # Prune walk: don't descend into artifact / universal-exclusion dirs
        # Also skip dirs that contain a sentinel file (e.g. pyvenv.cfg)
        dirs[:] = [d for d in dirs
                   if d not in all_artifact_dirs
                   and not any(fnmatch.fnmatch(d, p) for p in all_artifact_dirs if "*" in p)
                   and not is_artifact_dir(os.path.join(root, d))]

    return sorted(detected)


# ---------------------------------------------------------------------------
# Exclusion logic
# ---------------------------------------------------------------------------

def build_exclusion_patterns(languages: list[str]) -> list[str]:
    """Combine universal + language-specific exclusion patterns."""
    patterns: list[str] = list(UNIVERSAL_EXCLUSIONS)
    for lang in languages:
        for p in LANGUAGES[lang]["exclusions"]:
            if p not in patterns:
                patterns.append(p)
    return patterns


def is_excluded(name: str, patterns: list[str]) -> bool:
    """
    Check if a file/directory *name* (not full path) matches any exclusion pattern.
    Uses fnmatch for glob-style patterns.
    """
    for pattern in patterns:
        if fnmatch.fnmatch(name, pattern):
            return True
    return False


# Content-based sentinel files that mark a directory as a generated artifact.
# If a directory contains any of these files it is treated as an artifact dir
# regardless of its name (catches .venv312, .geovenv, .env_ml, etc.).
_ARTIFACT_SENTINELS: list[str] = [
    "pyvenv.cfg",           # any Python virtual environment
]


def is_artifact_dir(dirpath: str) -> bool:
    """Return True if the directory contains a known artifact sentinel file."""
    try:
        entries = set(os.listdir(dirpath))
    except (PermissionError, OSError):
        return False
    return bool(entries & set(_ARTIFACT_SENTINELS))


def should_skip_dir(dirpath: str, name: str, patterns: list[str]) -> bool:
    """Return True if this directory should be excluded from the copy."""
    return is_excluded(name, patterns) or is_artifact_dir(dirpath)


# ---------------------------------------------------------------------------
# File counting (for progress bar)
# ---------------------------------------------------------------------------

def count_files(src_path: str, patterns: list[str]) -> int:
    """Count files that would be copied, respecting exclusions."""
    total = 0
    for root, dirs, files in os.walk(src_path, topdown=True):
        dirs[:] = [d for d in dirs if not should_skip_dir(os.path.join(root, d), d, patterns)]
        for f in files:
            if not is_excluded(f, patterns):
                total += 1
    return total


# ---------------------------------------------------------------------------
# Copy / dry-run
# ---------------------------------------------------------------------------

def copy_tree(
    src_path: str,
    dst_path: str,
    patterns: list[str],
    dry_run: bool,
    verbose: bool,
    progress: Progress,
    task_id,
) -> tuple[int, int]:
    """
    Recursively copy src_path → dst_path, excluding anything matching patterns.
    Returns (copied_count, skipped_count).
    """
    copied = 0
    skipped = 0

    for root, dirs, files in os.walk(src_path, topdown=True):
        # Filter out excluded directories in-place so os.walk won't descend
        excluded_dirs = [d for d in dirs if should_skip_dir(os.path.join(root, d), d, patterns)]
        dirs[:] = [d for d in dirs if not should_skip_dir(os.path.join(root, d), d, patterns)]

        if verbose:
            for d in excluded_dirs:
                console.print(f"  [dim]skip dir : {escape(os.path.join(root, d))}[/dim]")

        # Compute the relative path from src root
        rel_root = os.path.relpath(root, src_path)
        dst_root = os.path.join(dst_path, rel_root) if rel_root != "." else dst_path

        # Create destination directory
        if not dry_run:
            os.makedirs(dst_root, exist_ok=True)

        for f in files:
            src_file = os.path.join(root, f)
            dst_file = os.path.join(dst_root, f)

            if is_excluded(f, patterns):
                skipped += 1
                if verbose:
                    console.print(f"  [dim]skip file: {escape(src_file)}[/dim]")
            else:
                if dry_run:
                    console.print(f"  [green]copy[/green] {escape(src_file)}  [dim]->[/dim]  {escape(dst_file)}")
                else:
                    shutil.copy2(src_file, dst_file)
                copied += 1
                progress.advance(task_id)

    return copied, skipped


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Copy a project directory without build artifacts and virtual environments.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  code-copy my_project ./backup/my_project
  code-copy ./src/webapp /tmp/webapp_clean --dry-run
  code-copy . ../project_copy --verbose
""",
    )
    parser.add_argument("source", help="Source project directory to copy.")
    parser.add_argument("destination", help="Destination path for the cleaned copy.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be copied/skipped without actually copying.",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Print each skipped directory and file.",
    )
    parser.add_argument(
        "--lang", "-l",
        action="append",
        metavar="LANGUAGE",
        help=(
            "Force a specific language to be included (can be repeated). "
            f"Available: {', '.join(LANGUAGES.keys())}"
        ),
    )

    args = parser.parse_args()

    src = os.path.realpath(os.path.expanduser(args.source))
    dst = os.path.realpath(os.path.expanduser(args.destination))

    # Validate source
    if not os.path.isdir(src):
        console.print(f"[red]Error:[/red] Source '{src}' does not exist or is not a directory.")
        sys.exit(1)

    # If destination is an existing directory, copy INTO it (like cp -r behaviour)
    if os.path.isdir(dst):
        dst = os.path.join(dst, os.path.basename(src))

    # Prevent destination-inside-source trap
    if dst.startswith(src + os.sep) or dst == src:
        console.print("[red]Error:[/red] Destination must not be inside the source directory.")
        sys.exit(1)

    # Check final destination does not already exist
    if os.path.exists(dst):
        console.print(f"[red]Error:[/red] Destination '{dst}' already exists. Remove it first.")
        sys.exit(1)

    # Detect languages
    detected = detect_languages(src)

    # Add forced languages
    if args.lang:
        for forced in args.lang:
            matched = [k for k in LANGUAGES if k.lower() == forced.lower()]
            if not matched:
                console.print(f"[yellow]Warning:[/yellow] Unknown language '{forced}'. Ignored.")
            else:
                for m in matched:
                    if m not in detected:
                        detected.append(m)
        detected = sorted(detected)

    if not detected:
        console.print(
            "[yellow]Warning:[/yellow] No known language detected. "
            "Copying without any artifact exclusions.\n"
            "Use [bold]--lang[/bold] to force a language."
        )

    # Build exclusion patterns
    patterns = build_exclusion_patterns(detected)

    # Print detection summary
    console.print()
    console.print(f"[bold]Source     :[/bold] {src}")
    console.print(f"[bold]Destination:[/bold] {dst}")
    console.print()

    table = Table(box=box.SIMPLE, show_header=True, header_style="bold cyan")
    table.add_column("Category", style="green")
    table.add_column("Excluded patterns")
    table.add_row("[dim]always[/dim]", ", ".join(UNIVERSAL_EXCLUSIONS))
    if detected:
        for lang in detected:
            excl = ", ".join(LANGUAGES[lang]["exclusions"])
            table.add_row(lang, excl)
    else:
        console.print("[yellow]Warning:[/yellow] No known language detected. "
                      "Only universal exclusions applied.\n"
                      "Use [bold]--lang[/bold] to force a language.")
    console.print(table)

    if args.dry_run:
        console.print("[bold yellow]--- DRY RUN — nothing will be written ---[/bold yellow]\n")

    # Count files for progress bar
    total_files = count_files(src, patterns)
    console.print(f"Files to copy: [bold]{total_files}[/bold]\n")

    # Run copy (or dry-run)
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TaskProgressColumn(),
        TextColumn("[dim]{task.completed}/{task.total} files[/dim]"),
        console=console,
        transient=not args.dry_run,
    ) as progress:
        task_id = progress.add_task(
            "[cyan]Copying...[/cyan]" if not args.dry_run else "[yellow]Scanning...[/yellow]",
            total=total_files,
        )

        copied, skipped = copy_tree(
            src, dst, patterns,
            dry_run=args.dry_run,
            verbose=args.verbose,
            progress=progress,
            task_id=task_id,
        )

    console.print()
    if args.dry_run:
        console.print(
            f"[bold]Dry-run complete.[/bold] "
            f"[green]{copied}[/green] files would be copied, "
            f"[yellow]{skipped}[/yellow] files would be skipped."
        )
    else:
        console.print(
            f"[bold green]Done.[/bold green] "
            f"[green]{copied}[/green] files copied to [bold]{escape(dst)}[/bold]"
            + (f", [yellow]{skipped}[/yellow] files skipped." if skipped else ".")
        )


if __name__ == "__main__":
    main()
