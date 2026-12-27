#!/usr/bin/env python3
"""Role Registry: resolve, list, and override workflow roles (t1)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

DEFAULT_ROLE = "default"
DEFAULT_WORKER = "deepseek"
MODE_DEFAULTS = {
    "ef": {
        "env": "HYBRID_EF_MODEL",
        "model": "meta/muse-ember-1.1",
        "effort": "low",
    },
    "normal": {
        "env": "HYBRID_NORMAL_MODEL",
        "model": "deepseek/deepseek-v4.1-flash",
        "effort": "off",
    },
}


def _default_builtin_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "roles"


def _default_user_dir() -> Path:
    return Path(os.path.expanduser("~/.config/hybrid-workflow/roles"))


def _read_role_file(directory: Path | None) -> dict[str, dict[str, Any]]:
    if directory is None:
        return {}
    path = Path(directory) / "roles.json"
    if not path.is_file():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    roles = data.get("roles", {})
    if not isinstance(roles, dict):
        return {}
    return roles


def load_registry(builtin_dir=None, user_dir=None) -> dict:
    """Load built-in roles merged with user override roles (user wins)."""
    builtin = _read_role_file(builtin_dir if builtin_dir is not None else _default_builtin_dir())
    user = _read_role_file(user_dir if user_dir is not None else _default_user_dir())
    merged: dict[str, dict[str, Any]] = {}
    for name, spec in builtin.items():
        merged[name] = dict(spec)
    for name, spec in user.items():
        merged[name] = dict(spec)
    return merged


def list_roles(builtin_dir=None, user_dir=None) -> list[dict]:
    """Return a deterministic list of role descriptors."""
    registry = load_registry(builtin_dir=builtin_dir, user_dir=user_dir)
    result: list[dict] = []
    for name in sorted(registry):
        spec = registry[name]
        result.append({
            "role": name,
            "description": spec.get("description", ""),
            "worker": spec.get("worker", DEFAULT_WORKER),
            "model": spec.get("model"),
            "effort": spec.get("effort"),
            "skill": spec.get("skill"),
            "read_only": bool(spec.get("read_only", False)),
        })
    return result


def _resolve_skill_dir(skill: str | None, user_dir, builtin_dir) -> str | None:
    if not skill:
        return None
    if user_dir is not None:
        candidate = Path(user_dir) / skill
        if candidate.is_dir():
            return str(candidate)
    if builtin_dir is not None:
        candidate = Path(builtin_dir) / skill
        if candidate.is_dir():
            return str(candidate)
    return None


def resolve_role(
    name: str,
    *,
    mode: str = "normal",
    builtin_dir=None,
    user_dir=None,
    env=None,
) -> dict:
    """Resolve a role name into concrete worker/model/effort/skill/read_only values."""
    environ = os.environ if env is None else env
    bdir = Path(builtin_dir) if builtin_dir is not None else _default_builtin_dir()
    udir = Path(user_dir) if user_dir is not None else _default_user_dir()
    if mode not in MODE_DEFAULTS:
        raise ValueError(f"unknown mode: {mode}")

    registry = load_registry(builtin_dir=bdir, user_dir=udir)
    if name not in registry:
        raise KeyError(name)
    spec = registry[name]

    worker = spec.get("worker") or DEFAULT_WORKER
    model = spec.get("model")
    effort = spec.get("effort")

    if name == DEFAULT_ROLE and model is None:
        mode_defaults = MODE_DEFAULTS[mode]
        model = environ.get(mode_defaults["env"]) or mode_defaults["model"]
        effort = mode_defaults["effort"]

    prefix = f"HYBRID_ROLE_{name.upper()}_"
    env_model = environ.get(prefix + "MODEL")
    env_effort = environ.get(prefix + "EFFORT")
    env_worker = environ.get(prefix + "WORKER")
    if env_model:
        model = env_model
    if env_effort:
        effort = env_effort
    if env_worker:
        worker = env_worker

    skill_dir = _resolve_skill_dir(spec.get("skill"), udir, bdir)
    return {
        "role": name,
        "worker": worker,
        "model": model,
        "effort": effort,
        "skill_dir": skill_dir,
        "read_only": bool(spec.get("read_only", False)),
    }


def cmd_list(args: argparse.Namespace) -> int:
    roles = list_roles(builtin_dir=args.builtin_dir, user_dir=args.user_dir)
    if args.json:
        print(json.dumps(roles, indent=2, ensure_ascii=False))
    else:
        for role in roles:
            print(
                f"{role['role']}\t{role['worker']}\t"
                f"{role['model'] or '-'}\t{role['effort'] or '-'}"
            )
    return 0


def cmd_resolve(args: argparse.Namespace) -> int:
    try:
        resolved = resolve_role(
            args.role,
            mode=args.mode,
            builtin_dir=args.builtin_dir,
            user_dir=args.user_dir,
        )
    except KeyError:
        valid = ", ".join(r["role"] for r in list_roles(
            builtin_dir=args.builtin_dir, user_dir=args.user_dir))
        print(
            f"error: unknown role '{args.role}'. Valid roles: {valid}",
            file=sys.stderr,
        )
        return 2
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(resolved, indent=2, ensure_ascii=False))
    else:
        for key in ("role", "worker", "model", "effort", "skill_dir", "read_only"):
            print(f"{key}: {resolved[key]}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Hybrid Workflow Role Registry.")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--builtin-dir", default=None, help="Override built-in roles dir.")
    common.add_argument("--user-dir", default=None, help="Override user roles dir.")
    sub = parser.add_subparsers(dest="command")

    p_list = sub.add_parser("list", parents=[common], help="List available roles.")
    p_list.add_argument("--json", action="store_true", help="Emit JSON.")
    p_list.set_defaults(func=cmd_list)

    p_resolve = sub.add_parser("resolve", parents=[common], help="Resolve a role.")
    p_resolve.add_argument("role", help="Role name to resolve.")
    p_resolve.add_argument("--mode", choices=("ef", "normal"), default="normal")
    p_resolve.add_argument("--json", action="store_true", help="Emit JSON.")
    p_resolve.set_defaults(func=cmd_resolve)

    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
