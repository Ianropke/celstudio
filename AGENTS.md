# CelStudio Agent Rules (`AGENTS.md`)

Gælder for alle AI-agenter og udviklingssessioner i dette repo (`github.com/Ianropke/celstudio`).

## Headless-Only Policy (Permanent)

- CelStudio drives udelukkende headless via **Python, MCP og CLI**. Ejeren bruger ikke appen eller UI'et.
- Rør ikke — og foreslå ikke arbejde på — frontend (HTML/CSS/JS), browser-E2E, SSE/UI-live-reload, UI-paneler (historikpanel, renderkø-UI, udkast-player) eller `.app`/DMG-pakning (`build_release_dmg.sh`), medmindre ejeren beder eksplicit om det.
- Eksisterende UI-kode behandles som frosset legacy: ødelæg ikke eksisterende tests bevidst, men udvid eller vedligehold den ikke.
- Nye funktioner bygges kun som deterministiske Python/MCP/CLI-tools med fælles MCP-konvolut (`engine/mcp_envelope.py`), mutationer gennem `engine/scene_store.py` og atomiske skrivninger via `studio_fabric.atomic_write_json`.
- Hold PR'er små og direkte mod `main` (ingen stacked PR'er) og hold `ubuntu-latest` Split-CI (`ci-fast`: `scripts/run_tests.py --fast` + `pytest -m "not macos_only"`, mål `< 90 s`; rene `docs/**`/`*.md`-PR'er kører kun hurtigt lint + agent-paritetstjek).

## Hands-off arbejdsgang

1. **Branch → PR → Merge (ingen venten på manuel godkendelse):**
   - Arbejd altid på en feature-/fix-branch (aldrig direkte på `main`).
   - Tjek altid `git rev-parse --abbrev-ref HEAD` før `git commit`/`git push`, da parallelle sessioner kan ændre HEAD.
   - Opret en pull request, vent til påkrævet `ci-fast` (`ubuntu-latest`) er grøn, og merge selv.
2. **Beskyttet `main` & Split-CI:**
   - `main` er beskyttet af branch protection — intet må merges uden grøn `ci-fast` (`ubuntu-latest`).
   - Tung Apple Silicon-verifikation (`macos-latest`, Swift-helpers, `-m macos_only` og `--full --ci`) kører ikke-blokerende i `.github/workflows/ci-macos.yml` (`push` på `main`, natlig `schedule` og `workflow_dispatch` med `cancel-in-progress: true`).
   - Brug ikke force-push til `main` og omgå ikke branch protection.
3. **Lokale tests før merge for det, CI ikke kan køre:**
   - CI (`scripts/run_tests.py --ci`) rapporterer tydeligt enhver sprunget test (`SKIP`) og tæller den **aldrig** som bestået.
   - Tests, der kræver Blender, `StudioLibrary`, Desktop-fixtures, `onnxruntime`, `cv2` eller `mlx`, skal køres lokalt på Apple Silicon før merge (`~/CelStudio/.venv/bin/python scripts/run_tests.py`). Kan de ikke køre, må der ikke merges.
4. **Ingen svækkelse af sikkerhedsnettet:**
   - Det er forbudt at slette, springe over eller svække tests, `ruff`-regler (`pyproject.toml`) eller CI-checks for at få grønt.
5. **Rollback ved fejl på `main`:**
   - Går `main` i stykker efter en merge, rul ændringen tilbage med det samme (`git revert` via PR eller direkte rollback) før nyt arbejde.
6. **Små commits & regressionstests:**
   - Én commit = ét formål.
   - Hver ny fejl skal have en målrettet regressionstest (eller et lint-tjek, hvis fejlen kan fanges statisk).

## Python & værktøjsstandard

- **Repo vs. runtime:** Git-repoet ligger i `~/dev/celstudio`. `~/CelStudio` er live-runtime uden `.git`.
- Fast Python-version: `.python-version` (`3.14`), matchende `~/CelStudio/.venv` og CI.
- Brug `~/CelStudio/.venv/bin/python` lokalt — ikke bar `python3` (Homebrew PATH kan pege på nyere version).
- Afhængigheder og lint-regler ligger i `pyproject.toml`.
- Kør `ruff check .` (fejlregler: `E9`, `F811`, `F821`) og relevante tests før enhver PR.
- Tjek `git status` før commit og fjern midlertidige testartefakter (fx `tests/qa_*.png`, `.scene_history/`).
- Ved nye MCP-værktøjer eller versionsbump: grep `tests/` for `len(tools)` og `.appversion`, så eksisterende assertions ikke brydes uforvarende.
- Ved ændringer i `engine/direction.py`, nye studio-værktøjer (`preflight`, `draft_pipeline`, `render_qa`) eller opdateringer i `film-critic.md`: tjek paritet i `.agents/rules/engine-affordances.md` og `.agents/skills/kreativ-indsparker/`, og kør `~/CelStudio/.venv/bin/python tests/test_kreativ_indsparker_hook.py`.
- Kun gratis værktøjer.

## Hvornår brugeren kontaktes

Arbejd autonomt, og kontakt kun ejeren hvis:
- noget koster penge,
- data, medier eller ikke-committet arbejde kan gå tabt,
- `scripts/sync_studio.sh` skal køres, eller en rettelse rammer CutStudio,
- tre forsøg i træk ikke giver grønt.
