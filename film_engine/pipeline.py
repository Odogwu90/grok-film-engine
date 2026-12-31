"""Project state management and end-to-end film production pipeline."""

from __future__ import annotations

import datetime
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from .cast import generate_cast_and_places, regenerate_single_ref
from .config import CostTracker, load_config, safe_print
from .cutter import build_final_cut
from .models import Script
from .parser import parse_script_file, parse_script_markdown, slugify
from .qc import run_qc_with_retakes
from .shooter import shoot_all_shots
from .voices import assign_voices
from .brain import rate_brain_history
from .local_rtx import LocalRTXClient
from .writer import write_script_from_idea, write_script_with_brain
from .xai_client import MockXAIClient, XAIClient


class FilmProject:
    """Manages one film project folder on disk (project.json, script.md, refs/, clips/, work/, final.mp4)."""

    def __init__(self, project_dir: str | Path, cfg: Optional[Dict[str, Any]] = None):
        self.dir = Path(project_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.cfg = cfg or load_config()
        self.state_path = self.dir / "project.json"
        self.refs_dir = self.dir / "refs"
        self.clips_dir = self.dir / "clips"
        self.qc_dir = self.dir / "qc"
        self.work_dir = self.dir / "work"
        self.final_mp4 = self.dir / "final.mp4"
        self.state: Dict[str, Any] = self._load_or_init_state()

    def _load_or_init_state(self) -> Dict[str, Any]:
        if self.state_path.exists():
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        return {
            "stage": "init",  # init | cast_pending_approval | cast_approved | shooting | qc | done | error
            "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "cast_approved": False,
            "voice_map": {},
            "shots": {},
            "cost": CostTracker(self.cfg["budget"]["max_usd_per_film"]).to_dict(),
            "script": None,
            "final_mp4": "",
            "report_path": "",
            "last_error": "",
        }

    def save(self) -> None:
        self.state["updated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
        self.state_path.write_text(json.dumps(self.state, indent=2), encoding="utf-8")

    def get_cost_tracker(self) -> CostTracker:
        return CostTracker.from_dict(
            self.state.get("cost", {}),
            default_max=float(self.cfg["budget"]["max_usd_per_film"]),
        )

    def _sync_cost(self, tracker: CostTracker) -> None:
        self.state["cost"] = tracker.to_dict()

    def make_client(
        self,
        mock: Optional[bool] = None,
        mock_clips_dir: Optional[str | Path] = None,
        mock_refs_dir: Optional[str | Path] = None,
        provider: Optional[str] = None,
    ):
        tracker = self.get_cost_tracker()
        if mock is True:
            eff_provider = "mock"
        elif provider:
            eff_provider = provider.strip().lower()
        elif mock is False:
            cfg_prov = str(self.cfg.get("generation", {}).get("provider", "xai")).lower()
            eff_provider = "xai" if cfg_prov == "mock" else cfg_prov
        else:
            eff_provider = str(self.cfg.get("generation", {}).get("provider", "mock")).lower()

        if eff_provider == "mock":
            return MockXAIClient(
                self.cfg,
                cost_tracker=tracker,
                mock_clips_dir=mock_clips_dir,
                mock_refs_dir=mock_refs_dir,
            )
        if eff_provider == "local_rtx":
            return LocalRTXClient(self.cfg, cost_tracker=tracker)
        return XAIClient(self.cfg, cost_tracker=tracker)

    def load_script(self) -> Script:
        if not self.state.get("script"):
            raise RuntimeError(f"No parsed script in {self.state_path}. Run parse/write first.")
        return Script.from_dict(self.state["script"])

    def save_script(self, script: Script) -> None:
        self.state["script"] = script.to_dict()
        (self.dir / "script.json").write_text(json.dumps(script.to_dict(), indent=2), encoding="utf-8")
        self.save()

    def ingest_script_file(self, script_path: str | Path) -> Script:
        raw = Path(script_path).read_text(encoding="utf-8")
        return self.ingest_script_markdown(raw)

    def ingest_script_markdown(self, markdown_text: str) -> Script:
        (self.dir / "script.md").write_text(markdown_text, encoding="utf-8")
        script = parse_script_markdown(markdown_text)
        # Preserve any existing voice assignments and ref images if re-ingesting
        assign_voices(script, existing_map=self.state.get("voice_map"))
        self.state["voice_map"] = {c.name: c.voice_id for c in script.characters}
        for s in script.shots:
            self.state["shots"].setdefault(s.id, {"status": "pending", "title": s.title})
        self.save_script(script)
        return script

    def write_from_brain(
        self,
        genre: Optional[str] = None,
        setting: Optional[str] = None,
        parts: int = 1,
        seed: Optional[int] = None,
        idea_hint: str = "",
        series: Optional[str] = None,
    ) -> Script:
        res = write_script_with_brain(
            genre=genre,
            setting=setting,
            parts=parts,
            seed=seed,
            idea_hint=idea_hint,
            series=series,
            project_slug=self.dir.name,
            out_dir=self.dir,
        )
        self.state["brain_meta"] = {
            "genre": res["genre"],
            "formula_id": res["formula_id"],
            "setting": res["setting"],
            "parts": res["parts"],
            "seed": res["seed"],
        }
        return self.ingest_script_markdown(res["scripts"][0])

    def rate_project(self, rating: int) -> int:
        r = max(1, min(5, int(rating)))
        self.state["rating"] = r
        self.save()
        rate_brain_history(self.dir.name, r)
        return r

    def write_from_idea(
        self,
        idea: str,
        client: XAIClient,
        series: str = "The Untold Lives",
        part_number: int = 1,
        setting: str = "Lagos, Nigeria",
    ) -> Script:
        md = write_script_from_idea(
            idea, client, series=series, part_number=part_number, setting=setting,
            out_path=self.dir / "script.md",
        )
        if client.cost:
            self._sync_cost(client.cost)
        return self.ingest_script_markdown(md)

    def step_cast(self, client: XAIClient, overwrite: bool = False) -> Dict[str, str]:
        script = self.load_script()
        # Refresh voices from live API if available (non-fatal if offline)
        avail_voices = None
        try:
            avail_voices = client.list_voices()
        except Exception:
            avail_voices = None
        vmap = assign_voices(script, existing_map=self.state.get("voice_map"), available_voices=avail_voices)
        self.state["voice_map"] = vmap

        created = generate_cast_and_places(script, self.refs_dir, client, self.cfg, overwrite=overwrite)
        if client.cost:
            self._sync_cost(client.cost)
        self.state["cast_approved"] = False
        self.state["stage"] = "cast_pending_approval"
        self.save_script(script)
        safe_print(
            f"[pipeline] Cast and places generated in {self.refs_dir}. "
            f"Inspect cast_sheet.jpg & places_sheet.jpg, then run approve-cast to continue."
        )
        return created

    def step_regen_ref(self, client: XAIClient, name: str, note: str = "") -> Path:
        script = self.load_script()
        out_p = regenerate_single_ref(script, self.refs_dir, client, self.cfg, name, extra_note=note)
        if client.cost:
            self._sync_cost(client.cost)
        self.save_script(script)
        return out_p

    def step_approve_cast(self) -> None:
        self.state["cast_approved"] = True
        self.state["stage"] = "cast_approved"
        self.save()
        safe_print(f"[pipeline] Cast approved for {self.dir.name}.")

    def step_shoot(
        self,
        client: XAIClient,
        only_shot_ids: Optional[List[str]] = None,
        overwrite: bool = False,
    ) -> Dict[str, Any]:
        if not self.state.get("cast_approved"):
            raise RuntimeError("Cast is not approved yet. Run approve-cast first.")
        script = self.load_script()
        self.state["stage"] = "shooting"
        self.save()

        def _on_done(meta: Dict[str, Any]) -> None:
            sid = meta["shot_id"]
            if meta.get("error"):
                self.state["shots"][sid] = {"status": "failed", "error": meta["error"]}
            else:
                self.state["shots"][sid] = {
                    "status": "done",
                    "clip_path": meta.get("clip_path", ""),
                    "prompt": meta.get("prompt", ""),
                    "reference_voices": meta.get("reference_voices", []),
                }
            if client.cost:
                self._sync_cost(client.cost)
            self.save()

        results = shoot_all_shots(
            script, self.clips_dir, client, self.cfg,
            only_shot_ids=only_shot_ids, overwrite=overwrite, on_shot_done=_on_done,
        )
        if client.cost:
            self._sync_cost(client.cost)
        self.save()
        return results

    def step_qc(self, client: Optional[XAIClient] = None, allow_retakes: bool = True) -> Dict[str, Any]:
        script = self.load_script()
        self.state["stage"] = "qc"
        self.save()
        summary = run_qc_with_retakes(
            script, self.clips_dir, self.qc_dir, client, self.cfg, allow_retakes=allow_retakes
        )
        for sid, rep in summary["shots"].items():
            self.state["shots"].setdefault(sid, {})["qc_passed"] = rep["passed"]
            self.state["shots"][sid]["qc_issues"] = rep["issues"]
            self.state["shots"][sid]["dialogue_match_score"] = rep["dialogue_match_score"]
        if client and client.cost:
            self._sync_cost(client.cost)
        self.save()
        return summary

    def step_cut(self, qc_summary: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        script = self.load_script()
        if qc_summary is None and (self.qc_dir / "qc_report.json").exists():
            qc_summary = json.loads((self.qc_dir / "qc_report.json").read_text(encoding="utf-8"))
        report = build_final_cut(
            script, self.clips_dir, self.work_dir, self.final_mp4,
            qc_summary, self.state.get("cost", {}), self.cfg,
        )
        self.state["stage"] = "done"
        self.state["final_mp4"] = str(self.final_mp4)
        self.state["report_path"] = str(self.dir / "report.json")
        self.save()
        return report
