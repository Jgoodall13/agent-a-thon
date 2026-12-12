"""Build the ERP Integrator demo video: slides + Azure AI Speech narration -> MP4.

    uv run --no-project --with pillow --with imageio-ffmpeg python video/build.py [crops|tts|slides|video|all|captions]

`captions` builds a second cut for social media: each slide scaled into the top of the frame, the narration
burned in as captions in the band below (timed to the pauses in each slide's audio), plus an .srt file.

Screenshots come from assets/ (not committed: the originals show IDs). Every crop below
leaves out the trace header (trace and conversation IDs) and the metadata pane
(subscription ID, user ID). Outputs go to video/out/ (ignored by git).
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import subprocess
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
IMAGES = ROOT / "docs" / "images"
OUT = ROOT / "video" / "out"
CROPS, AUDIO, SLIDE_DIR, SEGS = OUT / "img", OUT / "audio", OUT / "slides", OUT / "segments"
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
SPEECH_URL = "https://aif-agent-a-thon.cognitiveservices.azure.com/tts/cognitiveservices/v1"
VOICE = "en-US-AndrewMultilingualNeural"
RATE = "+10%"
LEAD, TAIL, FADE = 0.35, 0.7, 0.3  # seconds of silence before/after each slide's narration, and the fade
ACRONYMS = re.compile(r"\b(ERP|MCP|CI|API)\b")  # spelled out letter by letter
SAY_AS = r'<say-as interpret-as="characters">\1</say-as>'
CC, CC_SCALE = OUT / "cc", 0.87  # captioned cut: slide scaled to 87% at the top, captions in the band below

# name: (source, (left, top, right, bottom) in source pixels)
CROP = {
    "escalation": ("shot1.png", (41, 133, 2214, 1179)),
    "build_review": ("Screenshot 2026-12-10 180502.png", (46, 127, 2189, 1417)),
    "merge_card": ("Screenshot 2026-12-10 180653.png", (46, 1237, 2175, 1440)),
    "board": ("Screenshot 2026-12-10 181520.png", (15, 20, 1640, 500)),
    "traces": ("Screenshot 2026-12-10 181815.png", (37, 492, 2677, 943)),
    "trace_turn1": ("Screenshot 2026-12-10 181913.png", (16, 219, 1658, 1493)),
    "trace_release": ("Screenshot 2026-12-10 181924.png", (13, 422, 1666, 1524)),
    "foundry_evals": ("Screenshot 2026-12-10 182046.png", (37, 403, 2677, 523)),
    "toolboxes": ("Screenshot 2026-12-10 182122.png", (16, 31, 1152, 455)),
    "pr10": ("Screenshot 2026-12-10 182221.png", (30, 15, 1360, 960)),
    "issue9": ("Screenshot 2026-12-10 182233.png", (20, 30, 1395, 1030)),
    "actions": ("Screenshot 2026-12-10 182309.png", (365, 135, 2225, 870)),
    "bc_mcp": ("Screenshot 2026-12-10 182727.png", (165, 95, 2050, 1015)),
    "pr10_refused": ("last_shot.png", (245, 355, 1470, 1000)),
    "agent_details": ("Screenshot 2026-12-10 182145.png", (32, 26, 2207, 462)),
}


def img(name: str) -> Path:
    p = CROPS / f"{name}.png"
    return p if p.exists() else IMAGES / f"{name}.png"


def size(name: str) -> tuple[int, int]:
    from PIL import Image
    return Image.open(img(name)).size


def shot(name: str, max_w: int, max_h: int, label: str = "", marks: list[tuple[int, int, int, int]] = ()) -> str:
    """A screenshot card scaled to fit max_w x max_h, with highlight boxes in crop pixels."""
    w, h = size(name)
    s = min(max_w / w, max_h / h)
    boxes = "".join(
        f'<div class="mark" style="left:{l / w:.2%};top:{t / h:.2%};width:{(r - l) / w:.2%};height:{(b - t) / h:.2%}"></div>'
        for l, t, r, b in marks
    )
    cap = f'<div class="cap">{label}</div>' if label else ""
    return (f'<figure class="card">{cap}<div class="frame" style="width:{w * s:.0f}px;height:{h * s:.0f}px">'
            f'<img src="{img(name).as_uri()}">{boxes}</div></figure>')


def chips(*items: str) -> str:
    return '<div class="chips">' + "".join(f"<span>{i}</span>" for i in items) + "</div>"


def flow(*steps: str) -> str:
    parts = []
    for s in steps:
        human = s.startswith("!")
        parts.append(f'<div class="step{" human" if human else ""}">{s.lstrip("!")}</div>')
    return '<div class="flow">' + '<div class="arrow">→</div>'.join(parts) + "</div>"


SLIDES: list[dict] = [
    {
        "cls": "centered",
        "say": "This is ERP Integrator. When a new logistics partner signs on, an engineer spends days turning their API contract into a Business Central integration. ERP Integrator does it in under ten minutes: a multi-agent workflow built with Microsoft Agent Framework, hosted in Microsoft Foundry, with the engineer in charge.",
        "body": lambda: f"""
<div class="author"><img src="{(ASSETS / 'jacob.png').as_uri()}"><div><b>Jacob Goodall</b></div></div>
<div class="kicker">Microsoft Agent-a-thon · Level 3 Architect track</div>
<h1 class="hero">ERP Integrator</h1>
<p class="tagline">A logistics partner's API contract in. A reviewed, tested Business Central integration out,<br>with the engineer in charge.</p>
{flow("Partner contract", "Contract analyst<br>∥ ERP analyst", "Integration planner", "!Engineer decides<br>the gaps")}
{flow("3 builders<br>in parallel", "Review panel<br>(group chat)", "Issue, pull request<br>and CI", "!Engineer approves<br>the merge", "Merge")}
<div class="stats">
  <div><b>Days → minutes</b><span>by hand: days · hosted agent: under 10 minutes</span></div>
  <div><b>11 nodes · 4 patterns</b><span>sequential, concurrent, group chat, human in the loop</span></div>
  <div><b>Nothing writes to the ERP</b><span>read-only Business Central access; CI runs the code</span></div>
</div>
<div class="stack">Python · Microsoft Agent Framework · Microsoft Foundry hosted agent · Business Central MCP · Foundry IQ · GitHub Actions</div>
""",
    },
    {
        "say": "Eleven nodes, four orchestration patterns. Two analysts work in parallel, and the ERP analyst reads Business Central's live schema through a read-only MCP toolbox. The planner grounds every mapping in a Foundry IQ knowledge base. Three builders write the code, and a group-chat panel reviews it. GitHub sits behind a separate write toolbox.",
        "body": lambda: f"""
<h2>How it's built: one workflow, least privilege per node</h2>
<div class="row">
  {shot("workflow", 900, 860)}
  <div class="col">
    {shot("bc_mcp", 860, 400, "Business Central MCP: read-only configuration, edit tools blocked", [(730, 438, 1078, 482)])}
    {shot("toolboxes", 860, 300, "Foundry toolboxes: one per permission tier")}
    <ul class="points"><li>Every ERP field checked against the live schema</li><li>Code, not a model, acts on GitHub</li></ul>
  </div>
</div>""",
    },
    {
        "say": "Here's a real run on the hosted agent. We paste Fabrikam Logistics' onboarding request. In under two minutes, the agents cover all three operations, verify forty fields against live Business Central, and find one real gap: there's no field for carrier tracking. The agent doesn't invent one. It cites the runbook and asks.",
        "body": lambda: f"""
<h2>Live run: the agent finds a gap and asks the engineer</h2>
{chips("Foundry playground · hosted version 10", "1 min 49 s", "3 of 3 operations", "40 fields verified live", "1 blocking gap")}
<div class="center">{shot("escalation", 1800, 790, "", [(6, 675, 2142, 738), (6, 906, 922, 942)])}</div>""",
    },
    {
        "say": "The engineer approves. Three builders write eighteen hundred lines and thirty-nine tests. The review panel argues for three rounds, and the standards reviewer won't sign off on code that depends on a Business Central API nobody has built yet. So the panel rejects it.",
        "body": lambda: f"""
<h2>Three builders, then a review panel that says no</h2>
<div class="row">
  {shot("build_review", 1450, 860, "", [(3, 856, 2136, 918), (3, 982, 824, 1014)])}
  <div class="col side">
    <div class="note"><b>1,815 lines · 39 tests</b>three builders in parallel, on CRONUS's adapter template</div>
    <div class="note"><b>3 review rounds</b>security, standards and ERP reviewers vs. the author</div>
    <div class="note"><b>Rejected</b>the code depends on a custom Business Central API that doesn't exist yet</div>
  </div>
</div>""",
    },
    {
        "say": "The publisher still opens an issue and a draft pull request, with the full review record, and the project board updates itself.",
        "body": lambda: f"""
<h2>It ships to GitHub: issue, draft pull request, project board</h2>
<div class="row">
  {shot("pr10", 900, 850, "Draft pull request #10, with the review record")}
  <div class="col">
    {shot("board", 860, 260, "The project board moves by itself")}
    {shot("issue9", 860, 540, "Issue #9: operations, the engineer's decision, certification steps")}
  </div>
</div>""",
    },
    {
        "say": "CI fails one test, and the merge card recommends reject. We approved anyway, to test the guardrail. GitHub's branch ruleset refused the red build, and the agent put the pull request back to draft. A human decides, and the guardrails hold.",
        "body": lambda: f"""
<h2>Red CI: the agent recommends reject, and GitHub enforces it</h2>
<div class="center">{shot("merge_card", 1800, 200, "The merge card", [(10, 126, 1030, 156)])}</div>
<div class="row">
  {shot("trace_release", 840, 600, "Engineer clicks Approve: release → merge_pull_request is refused", [(140, 151, 1565, 184), (196, 870, 1540, 1051)])}
  {shot("pr10_refused", 920, 600, "PR #10: ready for review, refused, back to draft in 5 seconds", [(5, 10, 760, 48), (5, 107, 660, 145), (22, 384, 1140, 428)])}
</div>""",
    },
    {
        "say": "Evaluation runs in three layers. Deterministic gates run in GitHub Actions on every push. Ground truth on three partners passes every gate, even with a hidden prompt injection. And Foundry's evaluators score groundedness, relevance, task adherence and safety.",
        "body": lambda: f"""
<h2>Evaluated in three layers</h2>
<div class="center">{shot("foundry_evals", 1800, 140, "Foundry Evaluations: analysis quality, gpt-6.2-sol as judge")}</div>
<div class="row">
  {shot("actions", 960, 600, "1 · Deterministic gates in CI, every push")}
  <div class="col">
    <div class="note wide"><b>2 · Ground truth on 3 partners: every gate passes</b>full coverage · 0 invented ERP fields · 56/56 citations grounded · correct escalation · prompt injection ignored</div>
    {shot("foundry-evaluators", 840, 400, "3 · Foundry evaluators")}
  </div>
</div>""",
    },
    {
        "say": "Every hosted turn is traced in Foundry: every node, model call and tool call. The traces showed the review panel uses two-thirds of the tokens. That's our next optimisation.",
        "body": lambda: f"""
<h2>Traced on every turn</h2>
<div class="center">{shot("traces", 1800, 300, "Foundry traces: duration, tokens and cost per turn, by agent version")}</div>
<div class="row">
  {shot("trace_turn1", 760, 520, "One turn: nodes, model calls, read-only toolbox calls")}
  {shot("tokens-per-agent", 960, 520, "Input tokens per agent: the review panel is 68%")}
</div>""",
    },
    {
        "cls": "centered",
        "say": "It started as Foundry's workflow template, and grew one real node at a time. ERP Integrator: contract in, reviewed and tested pull request out, engineer in charge.",
        "body": lambda: f"""
<div class="kicker">From prototype to production</div>
<div class="timeline">
  <div>Foundry workflow<br>template</div><div class="arrow">→</div>
  <div>Stubbed graph,<br>hosted</div><div class="arrow">→</div>
  <div>Real agents,<br>one node at a time</div><div class="arrow">→</div>
  <div class="on">Hosted, evaluated,<br>traced</div>
</div>
<h1 class="hero small">Contract in. Reviewed, tested pull request out.<br>Engineer in charge.</h1>
<div class="links">github.com/Jgoodall13/agent-a-thon<br>github.com/Jgoodall13/cronus-integrations</div>
<div class="credits">All company and partner data is fictional (CRONUS USA, Inc.; Fabrikam Logistics). Built by Jacob Goodall with Claude Code. Narration: Azure AI Speech.</div>
""",
    },
]

CSS = """
*{box-sizing:border-box;margin:0;padding:0}
html,body{width:1920px;height:1080px;overflow:hidden}
body{background:radial-gradient(1200px 700px at 85% -10%,#1b2a4a 0%,transparent 60%),#0d1117;color:#e6edf3;
 font-family:"Segoe UI Variable Display","Segoe UI",sans-serif;padding:46px 64px 0;display:flex;flex-direction:column;gap:18px}
h2{font-size:46px;font-weight:600;letter-spacing:-.5px}
.kicker{font-size:24px;color:#8b98a9;letter-spacing:.5px;text-transform:uppercase;margin-top:40px}
.hero{font-size:112px;font-weight:700;letter-spacing:-2px;line-height:1.05}
.hero.small{font-size:64px;letter-spacing:-1px;margin-top:30px}
.tagline{font-size:34px;color:#c9d1d9;line-height:1.35;margin-bottom:22px}
.flow{display:flex;align-items:center;gap:14px}
.step{background:#161b22;border:1px solid #30363d;border-radius:14px;padding:14px 22px;font-size:24px;line-height:1.25;text-align:center;min-width:200px}
.step.human{background:#0d2a52;border-color:#2f81f7;color:#cfe3ff}
.arrow{color:#6e7a8a;font-size:30px}
.stats{display:flex;gap:22px;margin-top:26px}
.stats div{flex:1;background:#161b22;border:1px solid #30363d;border-radius:14px;padding:20px 24px}
.stats b{display:block;font-size:30px;margin-bottom:6px}
.stats span{font-size:21px;color:#8b98a9}
.stack{margin-top:auto;margin-bottom:40px;font-size:22px;color:#8b98a9}
.row{display:flex;gap:28px;align-items:flex-start;justify-content:center}
.col{display:flex;flex-direction:column;gap:20px}
.side{width:330px;margin-top:10px}
.center{display:flex;justify-content:center}
.card{display:flex;flex-direction:column;gap:8px}
.cap{font-size:20px;color:#8b98a9}
.frame{position:relative;border-radius:12px;overflow:hidden;border:1px solid #30363d;box-shadow:0 12px 40px rgba(0,0,0,.5);background:#fff}
.frame img{display:block;width:100%;height:100%}
.mark{position:absolute;border:3px solid #ffd166;border-radius:8px;box-shadow:0 0 0 4px rgba(255,209,102,.18),0 0 26px rgba(255,209,102,.45)}
.chips{display:flex;gap:12px;flex-wrap:wrap}
.chips span{background:#161b22;border:1px solid #30363d;border-radius:999px;padding:8px 18px;font-size:21px;color:#c9d1d9}
.note{background:#161b22;border:1px solid #30363d;border-left:5px solid #2f81f7;border-radius:12px;padding:16px 20px;font-size:21px;color:#8b98a9;line-height:1.35}
.note b{display:block;font-size:25px;color:#e6edf3;margin-bottom:4px}
.note.wide{width:840px}
.points{font-size:22px;color:#c9d1d9;padding-left:26px;line-height:1.6}
.timeline{display:flex;align-items:center;gap:16px;margin-top:30px}
.timeline div:not(.arrow){background:#161b22;border:1px solid #30363d;border-radius:14px;padding:16px 24px;font-size:26px;text-align:center}
.timeline .on{background:#0d2a52;border-color:#2f81f7}
.links{font-size:30px;color:#79c0ff;margin-top:34px;line-height:1.5;font-family:"Cascadia Code",Consolas,monospace}
.credits{margin-top:auto;margin-bottom:40px;font-size:20px;color:#6e7a8a}
body.centered{justify-content:center;padding-bottom:60px}
.author{position:absolute;top:52px;right:64px;display:flex;align-items:center;gap:20px}
.author img{width:136px;height:136px;border-radius:50%;object-fit:cover;border:3px solid #2f81f7;box-shadow:0 10px 30px rgba(0,0,0,.5)}
.author b{display:block;font-size:28px;font-weight:600}
.author span{display:block;font-size:19px;color:#8b98a9;line-height:1.35;margin-top:4px}
body.centered .kicker{margin-top:0}
body.centered .stack,body.centered .credits{position:absolute;left:64px;bottom:40px;margin:0}
"""

# The captioned cut: the slide's layout moves into a .stage scaled into the top of the frame; the background stays full-frame.
CSS_CC = f"""
body,body.centered{{padding:0;display:block}}
.stage{{position:relative;width:1920px;height:1080px;padding:46px 64px 0;display:flex;flex-direction:column;gap:18px;
 transform:scale({CC_SCALE});transform-origin:50% 0}}
body.centered .stage{{justify-content:center;padding-bottom:60px}}
"""


def crops() -> None:
    from PIL import Image
    CROPS.mkdir(parents=True, exist_ok=True)
    for name, (src, box) in CROP.items():
        im = Image.open(ASSETS / src)
        im.crop(box).save(CROPS / f"{name}.png")
        print(f"crop {name}: {box[2] - box[0]}x{box[3] - box[1]}")


def _token() -> str:
    return subprocess.run("az account get-access-token --resource https://cognitiveservices.azure.com "
                          "--query accessToken -o tsv", shell=True, capture_output=True, text=True, check=True).stdout.strip()


def tts() -> None:
    import urllib.request
    AUDIO.mkdir(parents=True, exist_ok=True)
    token = None
    for i, slide in enumerate(SLIDES, 1):
        text = slide["say"]
        key = hashlib.sha1(f"{VOICE}|{RATE}|{text}".encode()).hexdigest()[:10]
        out = AUDIO / f"s{i:02d}-{key}.wav"
        if not out.exists():
            token = token or _token()
            ssml = (f"<speak version='1.0' xml:lang='en-US'><voice name='{VOICE}'><prosody rate='{RATE}'>"
                    f"{ACRONYMS.sub(SAY_AS, html.escape(text, quote=False))}</prosody></voice></speak>")
            req = urllib.request.Request(SPEECH_URL, data=ssml.encode(), method="POST", headers={
                "Authorization": f"Bearer {token}", "Content-Type": "application/ssml+xml",
                "X-Microsoft-OutputFormat": "riff-48khz-16bit-mono-pcm", "User-Agent": "erp-integrator-video"})
            with urllib.request.urlopen(req, timeout=60) as r:
                out.write_bytes(r.read())
        for old in AUDIO.glob(f"s{i:02d}-*.wav"):
            if old != out:
                old.unlink()
        slide["wav"] = out
    total = 0.0
    for i, slide in enumerate(SLIDES, 1):
        with wave.open(str(slide["wav"])) as w:
            d = w.getnframes() / w.getframerate()
        slide["dur"] = d
        total += d + LEAD + TAIL
        print(f"s{i:02d}: {d:5.1f}s  {len(slide['say'].split())} words")
    print(f"total with pauses: {total:.1f}s ({int(total // 60)}:{total % 60:04.1f})")


def slides(captioned: bool = False) -> None:
    folder = CC / "slides" if captioned else SLIDE_DIR
    folder.mkdir(parents=True, exist_ok=True)
    css = CSS + (CSS_CC if captioned else "")
    profile = OUT / "edge-profile"
    for i, slide in enumerate(SLIDES, 1):
        page = folder / f"s{i:02d}.html"
        body = f"<div class='stage'>{slide['body']()}</div>" if captioned else slide["body"]()
        page.write_text(f"<!DOCTYPE html><html><head><meta charset='utf-8'><style>{css}</style></head>"
                        f"<body class='{slide.get('cls', '')}'>{body}</body></html>", encoding="utf-8")
        png = folder / f"s{i:02d}.png"
        subprocess.run([EDGE, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
                        f"--user-data-dir={profile}", "--window-size=1920,1080", "--virtual-time-budget=3000",
                        f"--screenshot={png}", page.as_uri()], check=True, capture_output=True)
        print(f"slide {png.name}")


def video(captioned: bool = False) -> None:
    import imageio_ffmpeg
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    slide_dir, segs = (CC / "slides", CC / "segments") if captioned else (SLIDE_DIR, SEGS)
    segs.mkdir(parents=True, exist_ok=True)
    if "dur" not in SLIDES[0]:
        tts()
    listing = []
    for i, slide in enumerate(SLIDES, 1):
        d = LEAD + slide["dur"] + TAIL
        seg = segs / f"s{i:02d}.mp4"
        # Captions are burned in after the fade; ffmpeg runs in OUT so the filter's paths have no drive colon.
        burn = f",ass=cc/s{i:02d}.ass:fontsdir=cc/fonts" if captioned else ""
        subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-loop", "1", "-framerate", "30", "-i", str(slide_dir / f"s{i:02d}.png"),
                        "-i", str(slide["wav"]), "-filter_complex",
                        f"[0:v]scale=1920:1080,format=yuv420p,fade=t=in:st=0:d={FADE},fade=t=out:st={d - FADE:.3f}:d={FADE}{burn}[v];"
                        f"[1:a]volume=5dB,adelay={int(LEAD * 1000)}:all=1,apad,atrim=0:{d:.3f},aformat=channel_layouts=stereo[a]",
                        "-map", "[v]", "-map", "[a]", "-t", f"{d:.3f}", "-r", "30", "-c:v", "libx264", "-preset", "medium",
                        "-crf", "18", "-tune", "stillimage", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", str(seg)],
                       check=True, cwd=OUT)
        listing.append(f"file '{seg.as_posix()}'")
    (segs / "list.txt").write_text("\n".join(listing), encoding="utf-8")
    final = OUT / ("erp-integrator-demo-captions.mp4" if captioned else "erp-integrator-demo.mp4")
    subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(segs / "list.txt"),
                    "-c", "copy", "-movflags", "+faststart", str(final)], check=True)
    print(f"video {final} ({final.stat().st_size / 1e6:.1f} MB)")


# --- captions ---------------------------------------------------------------------------------------------

NBSP = "\u00a0"  # glues the words of a phrase so no caption breaks inside it
KEEP = ["pull request", "Business Central", "eighteen hundred", "Microsoft Agent Framework", "Microsoft Foundry",
        "Foundry IQ", "GitHub Actions", "prompt injection", "merge card", "review panel", "Fabrikam Logistics'"]
SOFT = {"and", "but", "so", "with", "that", "in", "on", "to", "for", "through", "against"}


def _chunks(text: str, limit: int = 90) -> list[str]:
    """Narration -> caption chunks: sentence by sentence; a long sentence splits at a comma, or before 'and', near the middle."""
    for phrase in KEEP:
        text = text.replace(phrase, phrase.replace(" ", NBSP))

    def split(s: str) -> list[str]:
        if len(s) <= limit:
            return [s]
        mid = len(s) / 2
        cuts = [m.end() for m in re.finditer(r", ", s)] + [m.start() + 1 for m in re.finditer(r" (?=(?:and|but|so|with) )", s)]
        cuts = [c for c in cuts if 20 <= c <= len(s) - 20]
        if cuts:
            cut = min(cuts, key=lambda c: abs(c - mid))
        else:  # any space, preferring one before a word that starts a phrase
            cut = min((m.start() + 1 for m in re.finditer(" ", s)),
                      key=lambda c: abs(c - mid) - (12 if s[c:].split(" ", 1)[0] in SOFT else 0))
        return split(s[:cut].strip()) + split(s[cut:].strip())

    chunks = [c for sent in re.split(r"(?<=[.!?:]) +", text.strip()) for c in split(sent)]
    merged: list[str] = []
    for c in chunks:  # don't flash a fragment like "ERP Integrator:" on its own
        if merged and len(merged[-1]) < 20 and len(merged[-1]) + len(c) < limit:
            merged[-1] += " " + c
        else:
            merged.append(c)
    return merged


def _wrap(s: str, width: int = 46, most: int = 52) -> list[str]:
    """One line, or two near-balanced ones, breaking after a comma or before 'and' where that keeps both lines short."""
    if len(s) <= width:
        return [s.replace(NBSP, " ")]
    words = s.split(" ")
    pairs = [(" ".join(words[:i]), " ".join(words[i:])) for i in range(1, len(words))]
    short = [ab for ab in pairs if max(len(ab[0]), len(ab[1])) <= most] or pairs

    def score(ab: tuple[str, str]) -> float:
        a, b = ab
        bonus = 8 if a[-1] in ",:" or b.split(" ", 1)[0] in SOFT else 0
        return max(len(a), len(b)) - bonus
    a, b = min(short, key=score)
    return [a.replace(NBSP, " "), b.replace(NBSP, " ")]


def _pauses(ffmpeg: str, wav: Path, dur: float) -> tuple[float, float, list[tuple[float, float]]]:
    """(speech start, speech end, pauses inside the speech) from ffmpeg's silencedetect."""
    err = subprocess.run([ffmpeg, "-hide_banner", "-i", str(wav), "-af", "silencedetect=noise=-45dB:d=0.12", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    starts = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", err)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", err)] + [dur] * 2
    gaps = list(zip(starts, ends))
    s0 = gaps.pop(0)[1] if gaps and gaps[0][0] < 0.05 else 0.0
    e0 = gaps.pop()[0] if gaps and gaps[-1][1] > dur - 0.05 else dur
    return s0, e0, gaps


def _ts(t: float, srt: bool) -> str:
    ms = round(max(t, 0.0) * 1000)
    if not srt:
        ms = round(ms / 10) * 10  # ASS counts centiseconds
    h, m, s, ms = ms // 3_600_000, ms // 60_000 % 60, ms // 1000 % 60, ms % 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}" if srt else f"{h}:{m:02d}:{s:02d}.{ms // 10:02d}"


ASS_HEAD = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: CC,Segoe UI Semibold,42,&H00F3EDE6,&H00FFFFFF,&H00110D0D,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,120,120,18,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def captions() -> None:
    """Time each caption chunk to the narration (snapping to pauses), then write per-slide .ass and one .srt."""
    import shutil
    import imageio_ffmpeg
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    (CC / "fonts").mkdir(parents=True, exist_ok=True)
    shutil.copy(r"C:\Windows\Fonts\seguisb.ttf", CC / "fonts" / "seguisb.ttf")
    if "dur" not in SLIDES[0]:
        tts()
    srt, n, offset = [], 0, 0.0
    for i, slide in enumerate(SLIDES, 1):
        chunks = _chunks(slide["say"])
        s0, e0, gaps = _pauses(ffmpeg, slide["wav"], slide["dur"])
        times, t = [s0], s0
        for k in range(1, len(chunks)):
            est = t + (e0 - t) * len(chunks[k - 1]) / sum(len(c) for c in chunks[k - 1:])
            ends_sentence = chunks[k - 1][-1] in ".!?:"
            # The voice pauses only at punctuation; a cut elsewhere (before "that") stays at the estimate.
            near = [g for g in gaps if (g[0] + g[1]) / 2 > t + 0.4 and abs((g[0] + g[1]) / 2 - est) < 1.5] \
                if chunks[k - 1][-1] in ",.!?:" else []
            if near:  # nearest pause, favouring long pauses at a sentence end
                g = min(near, key=lambda g: abs((g[0] + g[1]) / 2 - est) - (1.5 * (g[1] - g[0]) if ends_sentence else 0))
                b = (g[0] + g[1]) / 2
            else:
                b = est
            print(f"  s{i:02d} cut {k}: estimate {est:5.2f}s -> {b:5.2f}s {'(pause)' if near else '(no pause found)'}")
            times.append(b)
            t = b
        times.append(e0 + 0.4)
        events = []
        for k, c in enumerate(chunks):
            start, end = LEAD + times[k] - (0.1 if k == 0 else 0.0), LEAD + times[k + 1]
            lines = _wrap(c)
            events.append(f"Dialogue: 0,{_ts(start, False)},{_ts(end, False)},CC,,0,0,0,," + r"\N".join(lines))
            n += 1
            srt += [str(n), f"{_ts(offset + start, True)} --> {_ts(offset + end, True)}", *lines, ""]
        (CC / f"s{i:02d}.ass").write_text(ASS_HEAD + "\n".join(events) + "\n", encoding="utf-8")
        offset += LEAD + slide["dur"] + TAIL
    (OUT / "erp-integrator-demo.srt").write_text("\n".join(srt), encoding="utf-8")
    print(f"captions: {n} cues, {OUT / 'erp-integrator-demo.srt'}")


def script() -> None:
    lines = ["# ERP Integrator demo video: narration", "", f"Voice: {VOICE} (Azure AI Speech)", ""]
    for i, s in enumerate(SLIDES, 1):
        lines += [f"## Slide {i}", "", s["say"], ""]
    (ROOT / "video" / "narration.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    step = sys.argv[1] if len(sys.argv) > 1 else "all"
    if step in ("crops", "all"):
        crops()
    if step in ("tts", "all"):
        tts()
    if step in ("slides", "all"):
        slides()
    if step in ("video", "all"):
        video()
    if step == "captions":
        tts()
        slides(captioned=True)
        captions()
        video(captioned=True)
    script()
