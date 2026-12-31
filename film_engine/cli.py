"""Command-line interface for Grok Film Engine.

Examples:
  python -m film_engine run script.md --out projects/gateman_p1
  python -m film_engine approve-cast --out projects/gateman_p1
  python -m film_engine regen-ref --out projects/gateman_p1 --name Chidi --note "older, 28 years old"
  python -m film_engine write "A quiet driver owns the hotel" --out projects/driver_p1
  python -m film_engine serve --port 8766
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import List, Optional

from .config import BudgetExceededError, ensure_utf8_stdio, load_config, safe_print
from .office_integration import run_server
from .parser import slugify
from .pipeline import FilmProject


def _add_common_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--config", default=None, help="Optional JSON/YAML config override file")
    p.add_argument("--mock", action="store_true", help="Run in offline mock mode (zero API spend)")
    p.add_argument("--provider", default=None, choices=["mock", "xai", "local_rtx"], help="Override generation provider")
    p.add_argument("--mock-clips", default=None, help="Directory of sample shotXX.mp4 files for mock mode")
    p.add_argument("--mock-refs", default=None, help="Directory of sample ref PNG/JPG files for mock mode")


def _default_out_dir(name: str, cfg: dict) -> Path:
    return Path(cfg.get("server", {}).get("projects_dir", "projects")) / slugify(name)


def cmd_run(args: argparse.Namespace, cfg: dict) -> int:
    source = Path(args.source)
    out_dir = Path(args.out) if args.out else _default_out_dir(source.stem if source.exists() else args.source[:30], cfg)
    proj = FilmProject(out_dir, cfg=cfg)
    client = proj.make_client(mock=True if args.mock else None, mock_clips_dir=args.mock_clips, mock_refs_dir=args.mock_refs, provider=args.provider)

    if source.exists() and source.is_file():
        script = proj.ingest_script_file(source)
        safe_print(f"[run] Parsed script: {script.title} ({len(script.characters)} chars, {len(script.places)} places, {len(script.shots)} shots)")
    else:
        wprov = str(cfg.get("writer", {}).get("provider", "brain")).lower()
        if wprov == "brain" and not args.mock:
            safe_print("[run] Generating script offline via Directing Brain...")
            script = proj.write_from_brain(idea_hint=args.source, series=args.series)
        elif wprov == "brain":
            safe_print("[run] Generating script offline via Directing Brain...")
            script = proj.write_from_brain(idea_hint=args.source, series=args.series)
        else:
            safe_print("[run] Generating script from idea via xAI writer...")
            script = proj.write_from_idea(args.source, client, series=args.series, part_number=args.part)
        safe_print(f"[run] Wrote script: {script.title} ({len(script.shots)} shots)")

    if not proj.state.get("cast_approved"):
        proj.step_cast(client, overwrite=args.overwrite)
        if not args.auto_approve:
            safe_print(
                f"\nSTOPPED FOR CAST APPROVAL.\n"
                f"Review: {proj.refs_dir / 'cast_sheet.jpg'} and {proj.refs_dir / 'places_sheet.jpg'}\n"
                f"To regenerate one face: python -m film_engine regen-ref --out {out_dir} --name <Name>\n"
                f"To approve and shoot:   python -m film_engine approve-cast --out {out_dir}"
                + (" --mock" if args.mock else "")
            )
            return 0
        proj.step_approve_cast()

    proj.step_shoot(client, overwrite=args.overwrite)
    qc_summary = proj.step_qc(client=client, allow_retakes=not args.no_retakes)
    report = proj.step_cut(qc_summary=qc_summary)
    safe_print(f"[run] Final video ready: {report['final_mp4']}")
    return 0


def cmd_write(args: argparse.Namespace, cfg: dict) -> int:
    wprov = "brain" if args.brain else str(cfg.get("writer", {}).get("provider", "brain")).lower()
    if wprov == "brain":
        slug_base = args.genre or (args.idea[:28] if args.idea else "brain_story")
        out_dir = Path(args.out) if args.out else _default_out_dir(slug_base, cfg)
        proj = FilmProject(out_dir, cfg=cfg)
        script = proj.write_from_brain(
            genre=args.genre or None,
            setting=args.setting or None,
            parts=args.parts,
            seed=args.seed,
            idea_hint=args.idea or "",
            series=args.series or None,
        )
        safe_print(
            f"[write:brain] Saved {args.parts} part(s) to {out_dir} "
            f"(Part 1: {script.title}, {len(script.shots)} shots)"
        )
        return 0
    if not args.idea:
        raise ValueError("Provide a story idea or pass --brain.")
    out_dir = Path(args.out) if args.out else _default_out_dir(args.idea[:30], cfg)
    proj = FilmProject(out_dir, cfg=cfg)
    client = proj.make_client(mock=True if args.mock else None, provider=args.provider)
    script = proj.write_from_idea(args.idea, client, series=args.series, part_number=args.part, setting=args.setting or "Lagos, Nigeria")
    safe_print(f"[write:xai] Saved script to {out_dir / 'script.md'} ({script.title}, {len(script.shots)} shots)")
    return 0


def cmd_rate(args: argparse.Namespace, cfg: dict) -> int:
    proj = FilmProject(args.out, cfg=cfg)
    r = proj.rate_project(args.stars)
    safe_print(f"[rate] Saved {r}/5 stars for {proj.dir.name} (used by Directing Brain recycler).")
    return 0


def cmd_approve_cast(args: argparse.Namespace, cfg: dict) -> int:
    proj = FilmProject(args.out, cfg=cfg)
    proj.step_approve_cast()
    if args.only_approve:
        return 0
    client = proj.make_client(mock=args.mock, mock_clips_dir=args.mock_clips, mock_refs_dir=args.mock_refs)
    proj.step_shoot(client, overwrite=args.overwrite)
    qc_summary = proj.step_qc(client=client, allow_retakes=not args.no_retakes)
    report = proj.step_cut(qc_summary=qc_summary)
    safe_print(f"[approve-cast] Final video ready: {report['final_mp4']}")
    return 0


def cmd_regen_ref(args: argparse.Namespace, cfg: dict) -> int:
    proj = FilmProject(args.out, cfg=cfg)
    client = proj.make_client(mock=args.mock, mock_refs_dir=args.mock_refs)
    out_p = proj.step_regen_ref(client, args.name, note=args.note)
    safe_print(f"[regen-ref] Updated {out_p}")
    return 0


def cmd_shoot(args: argparse.Namespace, cfg: dict) -> int:
    proj = FilmProject(args.out, cfg=cfg)
    client = proj.make_client(mock=args.mock, mock_clips_dir=args.mock_clips, mock_refs_dir=args.mock_refs)
    only = [s.strip() for s in args.shots.split(",")] if args.shots else None
    proj.step_shoot(client, only_shot_ids=only, overwrite=args.overwrite)
    return 0


def cmd_qc(args: argparse.Namespace, cfg: dict) -> int:
    proj = FilmProject(args.out, cfg=cfg)
    client = proj.make_client(mock=args.mock, mock_clips_dir=args.mock_clips, mock_refs_dir=args.mock_refs)
    summary = proj.step_qc(client=client, allow_retakes=not args.no_retakes)
    safe_print(
        f"[qc] Passed {summary['passed_shots']}/{summary['total_shots']} shots. "
        f"Failed: {summary['failed_shots']}. Retakes: {summary['retakes_performed']}"
    )
    return 0


def cmd_cut(args: argparse.Namespace, cfg: dict) -> int:
    proj = FilmProject(args.out, cfg=cfg)
    report = proj.step_cut()
    safe_print(f"[cut] Final MP4: {report['final_mp4']} ({report['final_probe'].get('duration')}s)")
    return 0


def cmd_episode(args: argparse.Namespace, cfg: dict) -> int:
    from .episode import join_episode
    swells = None
    if args.swells:
        swells = [tuple(float(x) for x in w.split("-")) for w in args.swells.split(",")]
    report = join_episode([Path(p) for p in args.parts], Path(args.out), cfg, title=args.title or "",
                          episode_label=args.label, summary=args.summary or "", swells=swells)
    safe_print(json.dumps(report, indent=2))
    return 0


def cmd_status(args: argparse.Namespace, cfg: dict) -> int:
    proj = FilmProject(args.out, cfg=cfg)
    summary = {
        "project": str(proj.dir),
        "stage": proj.state.get("stage"),
        "cast_approved": proj.state.get("cast_approved"),
        "voice_map": proj.state.get("voice_map"),
        "cost": proj.state.get("cost"),
        "final_mp4": proj.state.get("final_mp4"),
        "shots": {k: v.get("status") for k, v in proj.state.get("shots", {}).items()},
    }
    safe_print(json.dumps(summary, indent=2))
    return 0


def cmd_serve(args: argparse.Namespace, cfg: dict) -> int:
    host = args.host or cfg["server"]["host"]
    port = int(args.port or cfg["server"]["port"])
    projects_dir = Path(args.projects_dir or cfg["server"]["projects_dir"])
    run_server(host=host, port=port, projects_dir=projects_dir, cfg=cfg, default_mock=args.mock)
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ensure_utf8_stdio()
    parser = argparse.ArgumentParser(prog="film_engine", description="Grok Film Engine CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Run pipeline from a script.md file or plain story idea")
    p_run.add_argument("source", help="Path to script.md or a plain story idea string")
    p_run.add_argument("--out", default=None, help="Output project directory")
    p_run.add_argument("--series", default="The Untold Lives")
    p_run.add_argument("--part", type=int, default=1)
    p_run.add_argument("--auto-approve", action="store_true", help="Skip pausing after cast generation")
    p_run.add_argument("--overwrite", action="store_true", help="Regenerate existing refs/clips")
    p_run.add_argument("--no-retakes", action="store_true", help="Disable automatic QC retakes")
    _add_common_args(p_run)
    p_run.set_defaults(func=cmd_run)

    p_write = sub.add_parser("write", help="Generate a markdown script via Offline Brain (--brain) or story idea")
    p_write.add_argument("idea", nargs="?", default="", help="Optional story idea text")
    p_write.add_argument("--brain", action="store_true", help="Use offline Directing Brain (no AI, no network)")
    p_write.add_argument("--genre", default="", help="Genre: hidden_identity, revenge, betrayal, family_secret, comeback, comedy_skit")
    p_write.add_argument("--parts", type=int, default=1, help="Number of parts in series (1-10)")
    p_write.add_argument("--seed", type=int, default=None, help="Random seed for reproducible scripts")
    p_write.add_argument("--out", default=None, help="Output project directory")
    p_write.add_argument("--series", default="")
    p_write.add_argument("--part", type=int, default=1)
    p_write.add_argument("--setting", default="", help="Setting: Lagos, Abuja, Village, London")
    _add_common_args(p_write)
    p_write.set_defaults(func=cmd_write)

    p_rate = sub.add_parser("rate", help="Rate a film 1-5 stars so the Directing Brain learns your favourites")
    p_rate.add_argument("--out", required=True, help="Project directory")
    p_rate.add_argument("--stars", type=int, required=True, choices=[1, 2, 3, 4, 5])
    _add_common_args(p_rate)
    p_rate.set_defaults(func=cmd_rate)

    p_app = sub.add_parser("approve-cast", help="Approve cast and continue shooting, QC, and final cut")
    p_app.add_argument("--out", required=True, help="Project directory")
    p_app.add_argument("--only-approve", action="store_true", help="Only mark cast approved without shooting")
    p_app.add_argument("--overwrite", action="store_true")
    p_app.add_argument("--no-retakes", action="store_true")
    _add_common_args(p_app)
    p_app.set_defaults(func=cmd_approve_cast)

    p_reg = sub.add_parser("regen-ref", help="Regenerate one character portrait or place image")
    p_reg.add_argument("--out", required=True, help="Project directory")
    p_reg.add_argument("--name", required=True, help="Character or place name/slug")
    p_reg.add_argument("--note", default="", help="Optional extra direction")
    _add_common_args(p_reg)
    p_reg.set_defaults(func=cmd_regen_ref)

    p_shoot = sub.add_parser("shoot", help="Shoot clips for an approved project")
    p_shoot.add_argument("--out", required=True)
    p_shoot.add_argument("--shots", default="", help="Comma-separated shot IDs (e.g. shot01,shot05)")
    p_shoot.add_argument("--overwrite", action="store_true")
    _add_common_args(p_shoot)
    p_shoot.set_defaults(func=cmd_shoot)

    p_qc = sub.add_parser("qc", help="Run QC and optional auto-retakes")
    p_qc.add_argument("--out", required=True)
    p_qc.add_argument("--no-retakes", action="store_true")
    _add_common_args(p_qc)
    p_qc.set_defaults(func=cmd_qc)

    p_cut = sub.add_parser("cut", help="Build tight final MP4 from shot clips")
    p_cut.add_argument("--out", required=True)
    _add_common_args(p_cut)
    p_cut.set_defaults(func=cmd_cut)

    p_ep = sub.add_parser("episode", help="Join finished parts into one episode (Untold Lives law)")
    p_ep.add_argument("parts", nargs="+", help="Part project folders, in order")
    p_ep.add_argument("--out", required=True, help="Output folder for the episode")
    p_ep.add_argument("--title", default="")
    p_ep.add_argument("--label", default="Episode 1")
    p_ep.add_argument("--summary", default="", help="Text after 'A story of' in the Facebook caption")
    p_ep.add_argument("--swells", default="", help="Reveal swell windows, e.g. 72.5-78.5,90-97")
    _add_common_args(p_ep)
    p_ep.set_defaults(func=cmd_episode)

    p_st = sub.add_parser("status", help="Show project status JSON")
    p_st.add_argument("--out", required=True)
    _add_common_args(p_st)
    p_st.set_defaults(func=cmd_status)

    p_srv = sub.add_parser("serve", help="Run standalone web UI (default port 8766)")
    p_srv.add_argument("--host", default=None)
    p_srv.add_argument("--port", type=int, default=None)
    p_srv.add_argument("--projects-dir", default=None)
    _add_common_args(p_srv)
    p_srv.set_defaults(func=cmd_serve)

    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    try:
        return int(args.func(args, cfg))
    except BudgetExceededError as exc:
        safe_print(f"[BUDGET STOP] {exc}")
        return 2
    except Exception as exc:
        safe_print(f"[ERROR] {exc}")
        return 1
