"""Offline Directing Brain generator + history recycler (pure Python, zero AI, zero network).

Produces complete 9:16 vertical short-drama scripts in the exact Markdown format
of examples/The_Gateman_Part1.md, with multi-part series continuity, seeded randomness,
and rating-weighted formula remixing via brain/history.json.
"""

from __future__ import annotations

import datetime
import json
import random
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BRAIN_DIR = Path(__file__).resolve().parent
DATA_DIR = BRAIN_DIR / "data"
DEFAULT_HISTORY_PATH = BRAIN_DIR / "history.json"

BRAIN_GENRES = [
    "hidden_identity",
    "revenge",
    "betrayal",
    "family_secret",
    "comeback",
    "comedy_skit",
]

BRAIN_SETTINGS = ["Lagos", "Abuja", "Village", "London"]


def _load_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


class DirectingBrain:
    """Pure-Python offline directing brain with JSON story/character/place/dialogue banks."""

    def __init__(self, history_path: Optional[str | Path] = None):
        self.formulas_db = _load_json(DATA_DIR / "formulas.json")
        self.chars_db = _load_json(DATA_DIR / "characters.json")
        self.places_db = _load_json(DATA_DIR / "places.json")
        self.dialogue_db = _load_json(DATA_DIR / "dialogue.json")
        self.history_path = Path(history_path) if history_path else DEFAULT_HISTORY_PATH

    def load_history(self) -> List[Dict[str, Any]]:
        if not self.history_path.exists():
            return []
        try:
            data = json.loads(self.history_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def save_history(self, items: List[Dict[str, Any]]) -> None:
        self.history_path.parent.mkdir(parents=True, exist_ok=True)
        self.history_path.write_text(json.dumps(items, indent=2), encoding="utf-8")

    def rate_entry(self, key: str, rating: int) -> bool:
        """Store a manual 1-5 rating for a past film (matched by project slug, title, or entry id)."""
        rating = max(1, min(5, int(rating)))
        items = self.load_history()
        key_low = key.strip().lower()
        updated = False
        for item in reversed(items):
            if (
                str(item.get("id", "")).lower() == key_low
                or str(item.get("project_slug", "")).lower() == key_low
                or key_low in str(item.get("title", "")).lower()
            ):
                item["rating"] = rating
                updated = True
                break
        if not updated:
            items.append({
                "id": f"rated_{len(items) + 1}",
                "project_slug": key,
                "title": key,
                "genre": "",
                "formula_id": "",
                "rating": rating,
                "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            })
        self.save_history(items)
        return True

    def _pick_genre_and_formula(
        self,
        rng: random.Random,
        genre: Optional[str],
        history: List[Dict[str, Any]],
    ) -> Tuple[str, Dict[str, Any]]:
        genres_map = self.formulas_db["genres"]
        # Weight genres by past 4-5 star ratings when genre is auto/unspecified
        if genre and genre in genres_map:
            chosen_genre = genre
        else:
            genre_weights: Dict[str, float] = {g: 1.0 for g in genres_map}
            for item in history:
                g = item.get("genre", "")
                r = item.get("rating")
                if g in genre_weights and isinstance(r, (int, float)):
                    if r >= 4:
                        genre_weights[g] += (r - 2.5)
                    elif r <= 2:
                        genre_weights[g] = max(0.3, genre_weights[g] - 0.4)
            g_list = list(genre_weights.keys())
            w_list = [genre_weights[g] for g in g_list]
            chosen_genre = rng.choices(g_list, weights=w_list, k=1)[0]

        pool = list(genres_map[chosen_genre]["formulas"])
        used_ids = {item.get("formula_id") for item in history if item.get("formula_id")}
        fresh = [f for f in pool if f["id"] not in used_ids]
        candidates = fresh if fresh else pool

        # Prefer formulas from high-rated genres/remixes when recycling
        weights = []
        for f in candidates:
            w = 1.0
            for item in history:
                if item.get("formula_id") == f["id"] and isinstance(item.get("rating"), (int, float)):
                    if item["rating"] >= 4:
                        w += 1.5
                    elif item["rating"] <= 2:
                        w = max(0.2, w - 0.6)
            weights.append(w)

        formula = rng.choices(candidates, weights=weights, k=1)[0]
        return chosen_genre, formula

    def _build_cast(
        self,
        rng: random.Random,
        formula: Dict[str, Any],
        genre: str,
    ) -> Dict[str, Dict[str, str]]:
        male_names = list(self.chars_db["male_names"])
        female_names = list(self.chars_db["female_names"])
        rng.shuffle(male_names)
        rng.shuffle(female_names)

        # Infer hero gender from hook/role when female cues exist
        hook_low = formula["hook_tpl"].lower()
        hero_is_female = any(w in hook_low for w in ("she ", "her ", "bride", "housemaid", "girl"))
        hero_gender = "female" if hero_is_female else "male"
        hero_name = female_names.pop() if hero_is_female else male_names.pop()

        villain_is_female = rng.random() < 0.35 and genre != "comedy_skit"
        villain_gender = "female" if villain_is_female else "male"
        v_prefix = rng.choice(
            self.chars_db["villain_female_prefixes" if villain_is_female else "villain_male_prefixes"]
        )
        villain_base = female_names.pop() if villain_is_female else male_names.pop()
        villain_name = f"{v_prefix} {villain_base}"

        sidekick_is_female = not villain_is_female or rng.random() < 0.6
        sidekick_gender = "female" if sidekick_is_female else "male"
        sidekick_name = female_names.pop() if sidekick_is_female else male_names.pop()

        ally_is_female = True if rng.random() < 0.7 else False
        ally_gender = "female" if ally_is_female else "male"
        a_prefix = rng.choice(
            self.chars_db["elder_female_prefixes" if ally_is_female else "elder_male_prefixes"]
        )
        ally_name = f"{a_prefix} {female_names.pop() if ally_is_female else male_names.pop()}"

        auth_is_female = rng.random() < 0.2
        auth_gender = "female" if auth_is_female else "male"
        auth_prefix = "Madam" if auth_is_female else "Chief"
        auth_name = f"{auth_prefix} {female_names.pop() if auth_is_female else male_names.pop()}"

        role = formula.get("role", "Worker")
        hero_look = rng.choice(self.chars_db["hero_looks"][hero_gender])
        hero_costume = self.chars_db["hero_costumes"].get(
            role, "Wears simple everyday clothes with neat shoes."
        )

        return {
            "hero": {
                "name": hero_name,
                "gender": hero_gender,
                "obj": "her" if hero_is_female else "him",
                "poss": "her" if hero_is_female else "his",
                "subj": "she" if hero_is_female else "he",
                "desc": f"{hero_look}. {hero_costume}",
            },
            "villain": {
                "name": villain_name,
                "gender": villain_gender,
                "desc": rng.choice(self.chars_db["villain_looks"][villain_gender]),
            },
            "sidekick": {
                "name": sidekick_name,
                "gender": sidekick_gender,
                "desc": rng.choice(self.chars_db["sidekick_looks"][sidekick_gender]),
            },
            "ally": {
                "name": ally_name,
                "gender": ally_gender,
                "desc": rng.choice(self.chars_db["ally_looks"][ally_gender]),
            },
            "authority": {
                "name": auth_name,
                "gender": auth_gender,
                "desc": rng.choice(self.chars_db["authority_looks"][auth_gender]),
            },
        }

    def _fill(self, tpl: str, ctx: Dict[str, str]) -> str:
        out = tpl
        for k, v in ctx.items():
            out = out.replace("{" + k + "}", v)
        return out

    def _build_part_markdown(
        self,
        rng: random.Random,
        genre: str,
        formula: Dict[str, Any],
        cast: Dict[str, Dict[str, str]],
        places: List[Dict[str, str]],
        ctx: Dict[str, str],
        series_name: str,
        part_num: int,
        total_parts: int,
        setting: str,
    ) -> str:
        hero = cast["hero"]["name"]
        villain = cast["villain"]["name"]
        sidekick = cast["sidekick"]["name"]
        ally = cast["ally"]["name"]
        auth = cast["authority"]["name"]

        p_gate = places[0]["name"]
        p_lobby = places[1]["name"]
        p_office = places[2]["name"]
        p_night = places[3]["name"]
        p_climax = places[4]["name"] if len(places) > 4 else places[1]["name"]

        is_comedy = genre == "comedy_skit"
        is_finale = part_num == total_parts and total_parts > 1

        base_title = self._fill(formula["title_tpl"], ctx)
        hook = self._fill(formula["hook_tpl"], ctx)
        logline = self._fill(formula["logline_tpl"], ctx)
        end_card = "The End" if is_finale else f"Part {part_num + 1}"

        # Dialogue picks
        d_insult = self._fill(rng.choice(self.dialogue_db["comedy_setup" if is_comedy else "insult_hook"]), ctx)
        d_mock = self._fill(rng.choice(self.dialogue_db["mockery"]), ctx)
        d_ally = self._fill(rng.choice(self.dialogue_db["ally_concern"]), ctx)
        d_hero_calm = self._fill(rng.choice(self.dialogue_db["hero_calm_reply"]), ctx)
        d_scheme = self._fill(rng.choice(self.dialogue_db["villain_scheme"]), ctx)
        d_confront = self._fill(rng.choice(self.dialogue_db["confrontation"]), ctx)
        d_obedient = self._fill(rng.choice(self.dialogue_db["hero_obedient"]), ctx)
        d_auth = self._fill(rng.choice(self.dialogue_db["authority_reveal"]), ctx)
        d_decision = self._fill(rng.choice(self.dialogue_db["hero_decision"]), ctx)

        if is_comedy:
            d_end_a = self._fill(rng.choice(self.dialogue_db["comedy_punchline"]), ctx)
            d_end_b = self._fill(rng.choice(self.dialogue_db["payoff_villain"]), ctx)
        elif is_finale:
            d_end_a = self._fill(rng.choice(self.dialogue_db["payoff_hero"]), ctx)
            d_end_b = self._fill(rng.choice(self.dialogue_db["payoff_villain"]), ctx)
        else:
            d_end_a = self._fill(rng.choice(self.dialogue_db["cliffhanger_villain"]), ctx)
            d_end_b = self._fill(rng.choice(self.dialogue_db["cliffhanger_ally"]), ctx)

        hum_beat = self._fill(formula["humiliation"], ctx)
        scheme_beat = self._fill(formula["scheme"], ctx)
        reveal_beat = self._fill(formula["reveal"], ctx)
        end_beat = self._fill(formula["payoff" if is_finale else "cliffhanger"], ctx)

        look_line = (
            f"Cinematic Nigerian drama set in {setting}, shot on ARRI Alexa, 35mm lens, shallow depth of field, "
            f"warm natural daylight with soft contrast, natural skin tones for dark skin, realistic faces, "
            f"no text, no subtitles, no music in the clip, natural room sound, Nigerian English accents, 9:16 vertical."
        )

        # Build 10 AI-friendly 8-second shots with ~2 s timed camera angles (simple physical actions, minimal props)
        end_tag = "PAYOFF" if is_finale else "CLIFFHANGER"
        end_speaker_a = hero.upper() if (is_finale or is_comedy) else villain.upper()
        end_speaker_b = villain.upper() if (is_finale or is_comedy) else ally.upper()

        md = f"""# TITLE: {base_title} — Part {part_num}

**Series:** {series_name} · {total_parts} parts · 9:16 vertical · target 75–85 s after tight cut
**Hook caption (top box, 0–3 s):** {hook}
**End card text (last 1 s):** {end_card}
**Logline:** {logline}

**Look for every clip:**
{look_line}

---

## CHARACTERS
- **{hero}**: {cast['hero']['desc']}
- **{villain}**: {cast['villain']['desc']}
- **{sidekick}**: {cast['sidekick']['desc']}
- **{ally}**: {cast['ally']['desc']}
- **{auth}**: {cast['authority']['desc']}

## PLACES
- **{places[0]['name']}**: {places[0]['description']}.
- **{places[1]['name']}**: {places[1]['description']}.
- **{places[2]['name']}**: {places[2]['description']}.
- **{places[3]['name']}**: {places[3]['description']}.
- **{p_climax}**: {(places[4] if len(places) > 4 else places[1])['description']}.

---

## SCENE 1: {p_gate}, morning

### SHOT 1 (HOOK, 8 s): {villain} humiliates {hero}
**Angles:** 0–2 s medium wide, {villain} walks up aggressively toward {hero} at the entrance · 2–4 s close-up, {villain} points sharply and {hum_beat} · 4–6 s close-up on {villain} shouting · 6–8 s close-up on {hero} standing completely still.
**{villain.upper()}** *(loudly, arrogant)*: "{d_insult}"

### SHOT 2 (8 s): {sidekick} laughs and mocks
**Angles:** 0–3 s medium, {sidekick} stands beside {villain} laughing openly while holding a phone · 3–5 s close-up on {sidekick}'s mocking smile · 5–8 s two-shot, {villain} and {sidekick} walk past {hero} laughing together.
**{sidekick.upper()}** *(laughing, mocking)*: "{d_mock}"

### SHOT 3 (8 s): {hero} stays calm
**Angles:** 0–3 s medium, {hero} watches them walk away without anger · 3–6 s extreme close-up of {hero}'s calm, observant eyes · 6–8 s close-up, a faint confident smile appears at the corner of {hero}'s mouth.
*(no dialogue: hold the silence)*

## SCENE 2: {p_lobby}, later that morning

### SHOT 4 (8 s): {ally} checks on {hero}
**Angles:** 0–3 s medium, {ally} walks over quietly and stands beside {hero} · 3–6 s over-the-shoulder on {hero} as {ally} speaks gently · 6–8 s close-up on {hero} nodding calmly.
**{ally.upper()}** *(quietly, worried)*: "{d_ally}"
**{hero.upper()}** *(calmly, warm)*: "{d_hero_calm}"

### SHOT 5 (8 s): {sidekick} tries to provoke {hero}
**Angles:** 0–2 s wide, {sidekick} strides across the floor and stops directly in front of {hero} · 2–5 s close-up, {sidekick} looks {hero} up and down with a smirk · 5–8 s close-up on {hero} stepping aside politely with zero reaction.
**{sidekick.upper()}** *(smirking)*: "Move aside. Do not block important people."

## SCENE 3: {p_office}, midday

### SHOT 6 (8 s): The secret plan is spoken
**Angles:** 0–3 s medium through the glass wall, {villain} sits back in the chair speaking on the phone while {sidekick} listens · 3–5 s close-up on {villain} laughing proudly and {scheme_beat} · 5–8 s wide from the hallway, {hero} pauses outside the glass listening carefully.
**{villain.upper()}** *(into the phone, cocky)*: "{d_scheme}"

### SHOT 7 (8 s): {villain} catches {hero} watching
**Angles:** 0–3 s extreme close-up of {hero}'s eyes narrowing with quiet focus · 3–5 s medium, {villain} glances through the glass and frowns · 5–8 s two-shot at the doorway as {villain} barks an order and {hero} nods once.
**{villain.upper()}** *(shouting)*: "{d_confront}"
**{hero.upper()}** *(calmly)*: "{d_obedient}"

## SCENE 4: {p_night}, night

### SHOT 8 (8 s): The truth is revealed
**Angles:** 0–3 s wide, {hero} sits alone under the soft night light · 3–5 s close-up, {hero} {reveal_beat} · 5–8 s close-up of the phone screen showing {auth} on a video call.
**{auth.upper()}** *(on the phone, warm authority)*: "{d_auth}"

### SHOT 9 (8 s): {hero} makes a decision
**Angles:** 0–3 s close-up on {hero}, tired yet determined · 3–6 s close-up on the phone screen as {auth} nods slowly · 6–8 s medium, {hero} stands up ready for morning.
**{hero.upper()}** *(firmly)*: "{d_decision}"

## SCENE 5: {p_climax}, next morning

### SHOT 10 ({end_tag}, 8 s): The turning point
**Angles:** 0–2 s wide, tension fills the room as everyone turns to look · 2–4 s medium, {end_speaker_a.title()} steps forward and {end_beat} · 4–6 s close-up on {villain}'s stunned reaction · 6–8 s tight close-up on {hero}'s steady eyes.
**{end_speaker_a}** *(sharp, intense)*: "{d_end_a}"
**{end_speaker_b}** *(shocked)*: "{d_end_b}"

---

## SOUND AND MUSIC
- Shots 1–2: punchy bass hit on the insult, then light rhythmic tension beat.
- Shot 3: drop music completely; let natural room silence hold the tension.
- Shots 4–5: soft emotional piano underneath the dialogue.
- Shots 6–7: low tense string drone rising during the secret scheme.
- Shots 8–9: warm quiet piano and cello during the night reveal.
- Shot 10: rising sting into hard cut on the final line.
- Mix: clear dialogue on top, music -18 dB under speech, final at -14 LUFS.

## EDIT NOTES
- Cut gently tight: keep >= 0.45 s padding around speech, never shorter than planned length minus 1.5 s, hard cuts only.
- Open straight on the confrontation; no calm start.
- Burned-in white centred subtitles with dark outline; hook caption top box 0–3 s; end card + Untold Lives outro.

## FACE AND CONTINUITY CHECKLIST
- Keep {hero}, {villain}, {sidekick}, {ally}, and {auth} strictly matched to their approved portraits and outfits across all shots.
- Keep physical actions simple (talking, walking, staring, holding phone) — avoid complex hand-to-hand props.

## CAPTION FOR POSTING
{hook} Watch until the end!
#TheUntoldLives #NigerianDrama #{setting} #ShortDrama #Karma
"""
        return md.strip() + "\n"

    def generate_series(
        self,
        genre: Optional[str] = None,
        setting: Optional[str] = None,
        parts: int = 1,
        seed: Optional[int] = None,
        idea_hint: str = "",
        series_name: Optional[str] = None,
        project_slug: str = "",
        record_history: bool = True,
    ) -> Dict[str, Any]:
        """Generate a 1-to-N part series with consistent cast and recorded history."""
        actual_seed = seed if seed is not None else random.SystemRandom().randint(1, 999_999)
        rng = random.Random(actual_seed)
        history = self.load_history()

        chosen_genre, formula = self._pick_genre_and_formula(rng, genre, history)
        chosen_setting = setting if setting in self.places_db else rng.choice(list(self.places_db.keys()))
        total_parts = max(1, min(10, int(parts)))

        cast = self._build_cast(rng, formula, chosen_genre)
        places = list(self.places_db[chosen_setting])
        company = rng.choice(self.formulas_db["companies"])
        amount = rng.choice(self.formulas_db["amounts"])
        role = formula.get("role", "Worker")
        company_type = formula.get("company_type", "Building")

        ctx = {
            "hero": cast["hero"]["name"],
            "hero_obj": cast["hero"]["obj"],
            "hero_poss": cast["hero"]["poss"],
            "hero_subj": cast["hero"]["subj"],
            "villain": cast["villain"]["name"],
            "sidekick": cast["sidekick"]["name"],
            "ally": cast["ally"]["name"],
            "authority": cast["authority"]["name"],
            "company": company,
            "amount": amount,
            "role": role,
            "role_low": role.lower(),
            "company_type": company_type,
            "company_type_low": company_type.lower(),
            "setting": chosen_setting,
        }

        ser = series_name or self.formulas_db["genres"][chosen_genre].get("series_default", "The Untold Lives")
        scripts_md: List[str] = []
        for p_num in range(1, total_parts + 1):
            md = self._build_part_markdown(
                rng, chosen_genre, formula, cast, places, ctx, ser, p_num, total_parts, chosen_setting
            )
            if idea_hint.strip() and p_num == 1:
                md = md.replace("**Logline:** ", f"**Logline:** ({idea_hint.strip()}) ", 1)
            scripts_md.append(md)

        base_title = self._fill(formula["title_tpl"], ctx)
        hook = self._fill(formula["hook_tpl"], ctx)

        if record_history:
            entry = {
                "id": f"brain_{actual_seed}_{len(history) + 1}",
                "project_slug": project_slug,
                "title": base_title,
                "genre": chosen_genre,
                "formula_id": formula["id"],
                "hook": hook,
                "setting": chosen_setting,
                "parts": total_parts,
                "seed": actual_seed,
                "rating": None,
                "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            }
            history.append(entry)
            self.save_history(history)

        return {
            "title": base_title,
            "genre": chosen_genre,
            "formula_id": formula["id"],
            "setting": chosen_setting,
            "hook": hook,
            "parts": total_parts,
            "seed": actual_seed,
            "scripts": scripts_md,
        }


def generate_brain_series(
    genre: Optional[str] = None,
    setting: Optional[str] = None,
    parts: int = 1,
    seed: Optional[int] = None,
    idea_hint: str = "",
    series_name: Optional[str] = None,
    project_slug: str = "",
    history_path: Optional[str | Path] = None,
) -> Dict[str, Any]:
    brain = DirectingBrain(history_path=history_path)
    return brain.generate_series(
        genre=genre,
        setting=setting,
        parts=parts,
        seed=seed,
        idea_hint=idea_hint,
        series_name=series_name,
        project_slug=project_slug,
    )


def generate_brain_script(
    genre: Optional[str] = None,
    setting: Optional[str] = None,
    seed: Optional[int] = None,
    idea_hint: str = "",
    series_name: Optional[str] = None,
    project_slug: str = "",
    history_path: Optional[str | Path] = None,
) -> str:
    res = generate_brain_series(
        genre=genre,
        setting=setting,
        parts=1,
        seed=seed,
        idea_hint=idea_hint,
        series_name=series_name,
        project_slug=project_slug,
        history_path=history_path,
    )
    return res["scripts"][0]


def rate_brain_history(
    key: str,
    rating: int,
    history_path: Optional[str | Path] = None,
) -> bool:
    brain = DirectingBrain(history_path=history_path)
    return brain.rate_entry(key, rating)
