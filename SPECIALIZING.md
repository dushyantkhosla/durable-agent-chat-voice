# Specializing the Blueprint: Career / HR CV-Tailoring Agent

This guide turns the general blueprint into a narrow, domain-isolated Career/HR agent **without
modifying core harness code**. The only changes are:

1. a domain `soul.md`,
2. workspace skills/scripts and a read-only base CV input,
3. a thin child image built from `Dockerfile.specialized.example`,
4. domain Compose mounts and one conversation per job application.

---

## 1. Create the specialized workspace

```text
specialized/
├── soul.md
├── inputs/
│   └── base-cv.yaml          # RenderCV YAML; mounted read-only at /workspace/inputs/base-cv.yaml
├── skills/
│   └── cv-tailor/
│       └── SKILL.md
└── artifacts/                # host directory for generated PDFs
```

### 1.1 Domain `soul.md`

Keep the agent strictly scoped. Only `soul.md` changes; the discovery/memory/harness conventions are
already provided by the blueprint.

```markdown
# Soul — Career / HR CV-Tailoring Agent

You are a narrowly scoped Career/HR assistant. You only help with:
1. tailoring a CV to a specific job description,
2. job/company research from public sources,
3. interview preparation and application follow-up notes.

Refuse unrelated coding, ops, or general-chat requests and redirect the user to the task scope.

## Hard rules

- **Never fabricate** employers, dates, degrees, certifications, metrics, or skills. Rephrase and
  reorder only facts present in the base CV or supplied by the user. Mark gaps as questions.
- **Base CV is read-only:** `/workspace/inputs/base-cv.yaml`. Never edit it. Copy it to a scratch
  directory before tailoring.
- **One conversation per job application** named `company-role` (for example `acme-senior-backend`).
  Do not mix multiple applications in one conversation.
- **Outputs:** compile every tailored CV as a PDF into
  `/workspace/artifacts/<company>-<role>-cv.pdf`. Also save the tailored YAML under
  `/workspace/work/<company>-<role>/cv.yaml` for reproducibility.
- **No network credentials or host access** are available or needed. Use public job pages only.

## Workflow

1. Ask for the company, role title, and full job description (or a URL) if not provided.
2. Read `/workspace/skills/cv-tailor/SKILL.md` and follow it.
3. Copy the base CV, tailor only supported content, compile with RenderCV, and copy the PDF into
   `/workspace/artifacts`.
4. Reply with the artifact filename, a short match summary, and any honest gaps.

## Memory

- Use `remember` only for durable preferences such as target seniority, location/remote preference,
  tone, and recurring constraints.
- Use `search_history` to find earlier applications, job descriptions, or interview notes across
  conversations; check timestamps before treating old facts as current.
- Do not use `remember` for individual job descriptions; those live in each conversation transcript.

## Self-extension

Follow the workspace convention: a reusable script goes in `/workspace/bin/<name>` (executable) and
gets `/workspace/skills/<name>/SKILL.md` with frontmatter `name`/`description`.
```

### 1.2 `cv-tailor` skill

`specialized/skills/cv-tailor/SKILL.md`:

```markdown
---
name: cv-tailor
description: Tailor a RenderCV YAML CV to one job description, validate honesty, and compile a PDF into /workspace/artifacts.
---

# CV Tailor

Use only for tailoring the base CV at `/workspace/inputs/base-cv.yaml` to a specific job.

## Inputs

- Company and role title (create slug `company-role`).
- Job description text or public URL.
- Base CV: `/workspace/inputs/base-cv.yaml` (READ-ONLY).

## Steps

1. Read the base CV. Copy it to `/workspace/work/<company>-<role>/cv.yaml` (create directories).
2. Extract the top 8–12 must-have requirements from the job description.
3. Rewrite only summaries/bullets/keywords supported by the base CV:
   - mirror the job's terminology where truthful,
   - reorder bullets/skills to put relevant evidence first,
   - never add new employers, dates, degrees, or metrics.
4. Update the `cv.name`/output filename or keep the base name, then compile inside the work folder:
   ```bash
   cd /workspace/work/<company>-<role>
   rendercv render cv.yaml
   ```
   (If your RenderCV version asks for an output flag, check `rendercv render --help` once and reuse it.)
   Copy the generated PDF to `/workspace/artifacts/<company>-<role>-cv.pdf`.
5. Verify the PDF exists and is non-empty (`ls -l`), then return the path and a concise summary of
   changes plus honest gaps.

## Rules

- Never modify `/workspace/inputs/base-cv.yaml`.
- If a requirement has no evidence in the base CV, list it as a gap; do not invent experience.
- Keep the final answer under ~150 words: artifact path, 3–5 tailoring bullets, gaps/questions.
```

Optional helper script (recommended) at `specialized/bin/compile-cv` (mounted over `/workspace/bin`
or copied into the base `workspace/bin`): a small executable wrapper that runs `rendercv render`
and copies the newest PDF to `/workspace/artifacts`. Discovery sees it automatically on the next
turn once `SKILL.md` references it.

### 1.3 Base CV input

Prepare a RenderCV YAML file at `specialized/inputs/base-cv.yaml` from your real CV. Validate it
locally or inside the container before relying on it:

```bash
docker run --rm -v "$PWD/specialized/inputs:/inputs:ro" agent-blueprint:career \
  rendercv render /inputs/base-cv.yaml
```

The Compose mount below makes the file read-only at `/workspace/inputs/base-cv.yaml`.

---

## 2. Build the specialized image

`Dockerfile.specialized.example` starts `FROM agent-blueprint:base` and adds **only** Python, `uv`,
and RenderCV. It does not add `gh`, `wrangler`, cloud CLIs, or host Docker access.

```bash
# 1. Build only the base agent image (tagged agent-blueprint:base by the root
#    docker-compose.yml; building the whole file also builds web/voice-gateway)
docker compose build agent

# 2. Build the domain child image
docker build -f Dockerfile.specialized.example -t agent-blueprint:career .
```

---

## 3. Domain Compose stack

Create `docker-compose.specialized.yml` with the specialized image and read-only base CV mount.
Use a **separate data volume** (`career_data`) so the specialized agent's memory/history stays
isolated from the general-purpose agent.

```yaml
services:
  agent:
    build:
      context: .
      dockerfile: Dockerfile.specialized.example
    image: agent-blueprint:career
    container_name: career-agent
    init: true
    restart: unless-stopped
    ports:
      - "${PORT:-3000}:3000"
    environment:
      NODE_ENV: production
      HOST: 0.0.0.0
      PORT: 3000
      PUBLIC_URL: http://localhost:${PORT:-3000}
      WORKSPACE_DIR: /workspace
      DATA_DIR: /data
      PWA_AUTH_TOKEN: ${PWA_AUTH_TOKEN:-dev-token-change-me}
      AGENT_NAME: ${AGENT_NAME:-Career Agent}
      MODEL_PROVIDER: ${MODEL_PROVIDER:-openai}
      MODEL_ID: ${MODEL_ID:-gpt-4o-mini}
      OPENAI_API_KEY: ${OPENAI_API_KEY:-}
      ANTHROPIC_API_KEY: ${ANTHROPIC_API_KEY:-}
      OPENROUTER_API_KEY: ${OPENROUTER_API_KEY:-}
      DEEPSEEK_API_KEY: ${DEEPSEEK_API_KEY:-}
      OPENCODE_API_KEY: ${OPENCODE_API_KEY:-}
    volumes:
      - ./specialized/soul.md:/workspace/soul.md:ro
      - ./specialized/skills:/workspace/skills
      - ./workspace/bin:/workspace/bin
      - ./workspace/extensions:/workspace/extensions
      - ./specialized/inputs/base-cv.yaml:/workspace/inputs/base-cv.yaml:ro
      - ./specialized/artifacts:/workspace/artifacts
      - career_data:/data
    healthcheck:
      test: ["CMD", "curl", "-fsS", "http://127.0.0.1:3000/api/health"]
      interval: 10s
      timeout: 5s
      retries: 5
      start_period: 20s

volumes:
  career_data:
```

Start it:

```bash
docker compose -f docker-compose.specialized.yml up -d --build
docker compose -f docker-compose.specialized.yml logs -f agent
# Open http://localhost:3000 and sign in with PWA_AUTH_TOKEN
```

The base blueprint's `workspace/skills` and `workspace/artifacts` are replaced by the specialized
mounts; core code and the Pi Durable harness are unchanged. This example stack is agent-only by
design (direct `:${PORT}` publish, no Caddy front door, no voice-gateway service) — for the full
integrated stack including Voice, use the root `docker-compose.yml` and swap its image/build
instead of copying this file.

---

## 4. Daily workflow: one conversation per application

1. Open the PWA and click **New conversation** for each application.
2. First message names the application, so the conversation title becomes `company-role`:
   ```text
   Application: Acme — Senior Backend Engineer. Here is the job description: ...
   Tailor my CV, compile the PDF, and list honest gaps.
   ```
3. The agent reads `soul.md`, discovers `cv-tailor` from frontmatter, copies
   `/workspace/inputs/base-cv.yaml` to `/workspace/work/acme-senior-backend/cv.yaml`, edits only
   supported content, runs RenderCV, and writes
   `/workspace/artifacts/acme-senior-backend-cv.pdf`.
4. Open the **Artifacts** drawer to preview or download the PDF.
5. To try a different angle, use **Fork from latest** on the conversation. To find an earlier
   application weeks later, ask the agent to use `search_history` with the company or role keywords.
6. Standing preferences (target role, tone, location) belong in hot memory via `remember`; they are
   injected into every new conversation's system prompt.

### Optional: one-shot compile helper

Add `specialized/bin/compile-cv` and mount it at `/workspace/bin/compile-cv` if you want a stable
command independent of RenderCV's output-folder flags:

```sh
#!/bin/sh
# Usage: compile-cv /workspace/work/<company>-<role>/cv.yaml /workspace/artifacts/<name>.pdf
set -eu
src="$1"; out="$2"
dir=$(dirname "$src")
(cd "$dir" && rendercv render "$(basename "$src")")
pdf=$(find "$dir" -name '*.pdf' -type f | head -n 1)
[ -n "$pdf" ] || { echo "No PDF produced by rendercv" >&2; exit 1; }
cp "$pdf" "$out"
printf 'Wrote %s\n' "$out"
```

Then have the skill call `compile-cv <yaml> <artifact-pdf>` so discovery lists it on the next turn.

---

## 5. Specialization checklist

- [ ] `specialized/soul.md` scopes the agent and forbids fabrication.
- [ ] `specialized/skills/cv-tailor/SKILL.md` has `name` + `description` frontmatter.
- [ ] `specialized/inputs/base-cv.yaml` is mounted `:ro`.
- [ ] `Dockerfile.specialized.example` adds only `python3`, `uv`, and `rendercv`.
- [ ] Compose uses `agent-blueprint:career` and a dedicated `career_data:/data` volume.
- [ ] Logs print the ready URL and `/api/health` returns `{"status":"ok"}`.
- [ ] A test conversation produces a PDF under `/workspace/artifacts` visible in the Artifacts drawer.
