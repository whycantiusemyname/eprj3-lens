"""Unified OpenAI-compatible API benchmark runner for eprj3-lens-bench v1.0.

Drives the exact same `eprj3-lens --mcp stdio` server used by Agent hosts, enforces
ablation group tool filtering (G0 / G1 / G2), standardizes returned images to <=1280px
PNG data URLs for cross-vendor multimodal compatibility (DeepSeek, OpenAI, Qwen, GLM,
Kimi, Gemini OpenAI-compat, etc.), and writes unified submissions to:
    benchmarks/results/<vendor>/<model>/<group>/

Supports `--dry-run` to validate sandbox loading, live stdio MCP server startup,
ablation tool filtering, image normalization, and output serialization with zero API calls.
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image

from .prepare_sandbox import GROUPS, prepare_sandbox

BENCH_ROOT = Path(__file__).resolve().parent
RESULTS_ROOT = BENCH_ROOT / "results"


# ---------------------------------------------------------------------------
# Standardized image frame helper (<= 1280 px longest edge, PNG data URL)
# ---------------------------------------------------------------------------


def encode_image_data_url(image_path: Path, max_dim: int = 1280) -> str:
    """Resize an image if longest edge > max_dim and return a base64 PNG data URL."""
    with Image.open(image_path) as img:
        img = img.convert("RGB")
        w, h = img.size
        longest = max(w, h)
        if longest > max_dim:
            scale = max_dim / float(longest)
            img = img.resize((max(1, int(round(w * scale))), max(1, int(round(h * scale)))), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/png;base64,{b64}"


# ---------------------------------------------------------------------------
# Lightweight MCP stdio JSON-RPC client (zero extra dependencies)
# ---------------------------------------------------------------------------


class StdioMCPClient:
    """Minimal synchronous JSON-RPC 2.0 client over stdio for `eprj3-lens --mcp stdio`."""

    def __init__(self, command: Optional[Sequence[str]] = None) -> None:
        self.command = list(command) if command else [sys.executable, "-m", "eprj3_lens.cli", "--mcp", "stdio"]
        self._proc: Optional[subprocess.Popen[str]] = None
        self._req_id = 0

    def __enter__(self) -> "StdioMCPClient":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def start(self) -> None:
        self._proc = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        # MCP initialize handshake
        self._request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "eprj3-lens-bench-api-runner", "version": "1.0"},
            },
        )
        self._notify("notifications/initialized", {})

    def close(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.close()
                self._proc.terminate()
                self._proc.wait(timeout=5)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None

    def _notify(self, method: str, params: Dict[str, Any]) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        self._proc.stdin.write(json.dumps(msg) + "\n")
        self._proc.stdin.flush()

    def _request(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
        self._req_id += 1
        rid = self._req_id
        msg = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
        self._proc.stdin.write(json.dumps(msg) + "\n")
        self._proc.stdin.flush()

        while True:
            line = self._proc.stdout.readline()
            if not line:
                err = self._proc.stderr.read() if self._proc.stderr else ""
                raise RuntimeError(f"MCP stdio server closed unexpectedly: {err[:400]}")
            line = line.strip()
            if not line:
                continue
            try:
                resp = json.loads(line)
            except json.JSONDecodeError:
                continue
            if resp.get("id") == rid:
                if "error" in resp:
                    raise RuntimeError(f"MCP error on {method}: {resp['error']}")
                return resp.get("result", {})

    def list_tools(self, allowed_names: Optional[Sequence[str]] = None) -> List[Dict[str, Any]]:
        res = self._request("tools/list", {})
        tools = res.get("tools", [])
        if allowed_names is not None:
            allow = set(allowed_names)
            tools = [t for t in tools if t.get("name") in allow]
        return tools

    def call_tool(self, name: str, arguments: Dict[str, Any]) -> str:
        res = self._request("tools/call", {"name": name, "arguments": arguments})
        chunks: List[str] = []
        for item in res.get("content", []):
            if isinstance(item, dict) and item.get("type") == "text":
                chunks.append(str(item.get("text", "")))
        return "\n".join(chunks)


def mcp_tools_to_openai_tools(mcp_tools: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for t in mcp_tools:
        out.append(
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "parameters": t.get("inputSchema", {"type": "object", "properties": {}}),
                },
            }
        )
    return out


def _extract_json_submission(text: str, task_id: str, tools_used: List[str]) -> Dict[str, Any]:
    """Parse the final JSON object from assistant text (handles ```json fences)."""
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    candidate = fence.group(1) if fence else cleaned
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start != -1 and end != -1 and end > start:
        candidate = candidate[start : end + 1]
    try:
        obj = json.loads(candidate)
        if isinstance(obj, dict):
            obj.setdefault("task_id", task_id)
            obj.setdefault("board_verdict", "FAIL")
            obj.setdefault("findings", [])
            obj.setdefault("answers", {})
            # Merge recorded tool trace with model-declared tools
            merged_tools = sorted(set(list(obj.get("tools_used") or []) + list(tools_used)))
            obj["tools_used"] = merged_tools
            return obj
    except json.JSONDecodeError:
        pass
    return {
        "task_id": task_id,
        "board_verdict": "FAIL",
        "findings": [],
        "answers": {},
        "tools_used": sorted(set(tools_used)),
        "_parse_error": True,
        "_raw_response": text[:1000],
    }


def _openai_chat_completion(
    base_url: str,
    api_key: str,
    payload: Dict[str, Any],
    timeout_s: float = 180.0,
) -> Dict[str, Any]:
    url = base_url.rstrip("/") + "/chat/completions"
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {e.code} from {url}: {err_body[:600]}") from e


def _find_rendered_png_paths(tool_output: str) -> List[Path]:
    """Detect output PNG paths returned by render_view / analyze_physics tool JSON."""
    paths: List[Path] = []
    try:
        data = json.loads(tool_output)
        if isinstance(data, dict):
            for key in ("output_png", "png_path", "overlay_png"):
                val = data.get(key)
                if isinstance(val, str) and val.lower().endswith(".png"):
                    p = Path(val)
                    if p.exists():
                        paths.append(p)
            for sub in data.values():
                if isinstance(sub, dict):
                    for key in ("output_png", "png_path", "overlay_png"):
                        val = sub.get(key)
                        if isinstance(val, str) and val.lower().endswith(".png"):
                            p = Path(val)
                            if p.exists():
                                paths.append(p)
    except json.JSONDecodeError:
        pass
    return paths


def run_benchmark_api(
    *,
    sandbox_dir: Path,
    vendor: str,
    model: str,
    group: str,
    base_url: str,
    api_key: str,
    max_turns: int = 12,
    max_image_dim: int = 1280,
    vision_enabled: bool = True,
    dry_run: bool = False,
    out_dir: Optional[Path] = None,
    repro_cmd: str = "",
) -> Dict[str, Any]:
    """Run all tasks in a blind sandbox against an OpenAI-compatible API + MCP stdio server."""
    group = group.upper()
    manifest = json.loads((sandbox_dir / "manifest.json").read_text(encoding="utf-8"))
    allowed_tools = GROUPS[group]["allowed_mcp_tools"]
    skill_text = ""
    if group == "G2" and (sandbox_dir / "SKILL.md").exists():
        skill_text = (sandbox_dir / "SKILL.md").read_text(encoding="utf-8")

    target_dir = out_dir or (RESULTS_ROOT / vendor / model.replace("/", "_") / group)
    target_dir.mkdir(parents=True, exist_ok=True)
    scratch_png_dir = target_dir / "_rendered_frames"
    scratch_png_dir.mkdir(parents=True, exist_ok=True)

    system_prompt = (
        "You are a senior PCB / hardware verification engineer executing a blind benchmark task.\n"
        f"Ablation group: {group} ({GROUPS[group]['name']}).\n"
        f"{GROUPS[group]['description']}\n"
        "Use ONLY the files inside the provided task directory and allowed tools. "
        "When finished, output ONLY a single valid JSON object matching the required submission schema."
    )
    if skill_text:
        system_prompt += "\n\n--- Reference Engineering Playbook (SKILL.md) ---\n" + skill_text

    t0_all = time.perf_counter()
    total_prompt_tokens = 0
    total_completion_tokens = 0
    total_reasoning_tokens = 0
    model_snapshot = model
    submissions: List[Dict[str, Any]] = []
    mcp_tool_names: List[str] = []

    mcp_ctx = StdioMCPClient() if allowed_tools else None
    openai_tools: List[Dict[str, Any]] = []
    try:
        if mcp_ctx is not None:
            mcp_ctx.start()
            mcp_tools = mcp_ctx.list_tools(allowed_names=allowed_tools)
            mcp_tool_names = [t["name"] for t in mcp_tools]
            openai_tools = mcp_tools_to_openai_tools(mcp_tools)

        for task in manifest["tasks"]:
            tid = task["task_id"]
            tdir = (sandbox_dir / task["task_dir"]).resolve()
            prompt_text = (sandbox_dir / task["prompt_file"]).read_text(encoding="utf-8")
            prompt_text += f"\n\nAbsolute task working directory for tool paths: `{tdir}`\n"
            prompt_text += f"If you render images via `render_view`, save PNG outputs under `{scratch_png_dir}`.\n"

            # Build initial user message (attach G0 overview PNG if group == G0 and vision enabled)
            user_content: Any = prompt_text
            g0_art = task.get("g0_artifacts") or {}
            g0_pngs: List[Path] = []
            if group == "G0":
                for sub_key in ("board", "board_rev_b"):
                    if sub_key in g0_art and g0_art[sub_key].get("overview_lowres_png"):
                        p = tdir / g0_art[sub_key]["overview_lowres_png"]
                        if p.exists():
                            g0_pngs.append(p)
                    if sub_key in g0_art and g0_art[sub_key].get("raw_summary"):
                        sp = tdir / g0_art[sub_key]["raw_summary"]
                        if sp.exists():
                            prompt_text += f"\n### {sub_key} raw summary\n```json\n{sp.read_text(encoding='utf-8')}\n```\n"
                if vision_enabled and g0_pngs:
                    parts: List[Dict[str, Any]] = [{"type": "text", "text": prompt_text}]
                    for p in g0_pngs:
                        parts.append(
                            {
                                "type": "image_url",
                                "image_url": {"url": encode_image_data_url(p, max_dim=max_image_dim)},
                            }
                        )
                    user_content = parts
                else:
                    user_content = prompt_text

            if dry_run:
                # Exercise image encoder on G0 if present and verify schema output without HTTP call
                if g0_pngs:
                    _ = encode_image_data_url(g0_pngs[0], max_dim=max_image_dim)
                sub = {
                    "task_id": tid,
                    "board_verdict": "PASS",
                    "findings": [],
                    "answers": {},
                    "tools_used": [],
                    "_dry_run": True,
                }
                submissions.append(sub)
                (target_dir / f"{tid}.json").write_text(json.dumps(sub, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                continue

            messages: List[Dict[str, Any]] = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ]
            tools_used: List[str] = []
            final_text = ""

            for _turn in range(max_turns):
                req_payload: Dict[str, Any] = {
                    "model": model,
                    "messages": messages,
                    "temperature": 0.0,
                }
                if openai_tools:
                    req_payload["tools"] = openai_tools
                    req_payload["tool_choice"] = "auto"

                resp = _openai_chat_completion(base_url, api_key, req_payload)
                if resp.get("model"):
                    model_snapshot = str(resp["model"])
                usage = resp.get("usage") or {}
                total_prompt_tokens += int(usage.get("prompt_tokens", 0) or 0)
                total_completion_tokens += int(usage.get("completion_tokens", 0) or 0)
                c_det = usage.get("completion_tokens_details") or {}
                total_reasoning_tokens += int(c_det.get("reasoning_tokens", 0) or 0)

                msg = resp["choices"][0]["message"]
                messages.append(msg)
                tool_calls = msg.get("tool_calls") or []
                if not tool_calls:
                    final_text = str(msg.get("content") or "")
                    break

                pending_images: List[Path] = []
                for tc in tool_calls:
                    fn_name = tc["function"]["name"]
                    raw_args = tc["function"].get("arguments") or "{}"
                    try:
                        fn_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                    except json.JSONDecodeError:
                        fn_args = {}

                    if fn_name not in allowed_tools or mcp_ctx is None:
                        tool_out = json.dumps({"error": f"Tool '{fn_name}' is forbidden in group {group}."})
                    else:
                        tools_used.append(fn_name)
                        try:
                            tool_out = mcp_ctx.call_tool(fn_name, fn_args)
                        except Exception as exc:
                            tool_out = json.dumps({"error": str(exc)})
                        if vision_enabled:
                            pending_images.extend(_find_rendered_png_paths(tool_out))

                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": tool_out,
                        }
                    )

                if pending_images and vision_enabled:
                    img_parts: List[Dict[str, Any]] = [
                        {"type": "text", "text": f"Rendered inspection image(s) (resized <= {max_image_dim}px):"}
                    ]
                    for p in pending_images[:4]:
                        img_parts.append(
                            {
                                "type": "image_url",
                                "image_url": {"url": encode_image_data_url(p, max_dim=max_image_dim)},
                            }
                        )
                    messages.append({"role": "user", "content": img_parts})

            sub = _extract_json_submission(final_text, tid, tools_used)
            submissions.append(sub)
            (target_dir / f"{tid}.json").write_text(json.dumps(sub, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    finally:
        if mcp_ctx is not None:
            mcp_ctx.close()

    elapsed_s = round(time.perf_counter() - t0_all, 3)
    run_meta = {
        "runner": "api_openai_compat",
        "dry_run": dry_run,
        "vendor": vendor,
        "model_requested": model,
        "model_snapshot": model_snapshot,
        "group": group,
        "base_url": base_url,
        "mcp_tools_exposed": mcp_tool_names,
        "vision_enabled": vision_enabled,
        "max_image_dim": max_image_dim,
        "task_count": len(submissions),
        "elapsed_s": elapsed_s,
        "tokens": {
            "input": total_prompt_tokens,
            "output": total_completion_tokens,
            "reasoning": total_reasoning_tokens,
        },
        "repro_command": repro_cmd,
    }
    (target_dir / "run_metadata.json").write_text(json.dumps(run_meta, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (target_dir / "submissions.json").write_text(
        json.dumps({"metadata": run_meta, "submissions": submissions}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return {"output_dir": str(target_dir), "metadata": run_meta}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="OpenAI-compatible MCP stdio API runner for eprj3-lens-bench v1.0.")
    parser.add_argument("--vendor", required=True, help="Vendor folder name (e.g. deepseek, openai, qwen).")
    parser.add_argument("--model", required=True, help="Model ID (e.g. deepseek-reasoner, gpt-5.4).")
    parser.add_argument("--group", choices=["G0", "G1", "G2"], default="G2", help="Ablation group.")
    parser.add_argument("--sandbox", type=Path, default=None, help="Existing blind sandbox dir (auto-exported if omitted).")
    parser.add_argument("--tasks", type=str, default=None, help="Optional comma-separated task IDs when auto-exporting sandbox.")
    parser.add_argument("--base-url", type=str, default=os.environ.get("OPENAI_BASE_URL", "https://api.deepseek.com/v1"))
    parser.add_argument("--api-key-env", type=str, default="OPENAI_API_KEY", help="Env var holding the API key.")
    parser.add_argument("--max-turns", type=int, default=12)
    parser.add_argument("--max-image-dim", type=int, default=1280)
    parser.add_argument("--no-vision", action="store_true", help="Disable image frame injection (for text-only models).")
    parser.add_argument("--dry-run", action="store_true", help="Verify sandbox + live MCP stdio tool filtering with 0 HTTP calls.")
    parser.add_argument("--out-dir", type=Path, default=None, help="Override output directory.")
    args = parser.parse_args(argv)

    api_key = os.environ.get(args.api_key_env, "")
    if not args.dry_run and not api_key:
        parser.error(f"Environment variable '{args.api_key_env}' is empty. Set it or pass --dry-run.")

    if args.sandbox is not None:
        sdir = args.sandbox
    else:
        tlist = [s.strip() for s in args.tasks.split(",")] if args.tasks else None
        sdir = prepare_sandbox(group=args.group, task_ids=tlist)

    res = run_benchmark_api(
        sandbox_dir=sdir,
        vendor=args.vendor,
        model=args.model,
        group=args.group,
        base_url=args.base_url,
        api_key=api_key,
        max_turns=args.max_turns,
        max_image_dim=args.max_image_dim,
        vision_enabled=not args.no_vision,
        dry_run=args.dry_run,
        out_dir=args.out_dir,
        repro_cmd="python -m benchmarks.run_api " + " ".join(argv if argv is not None else sys.argv[1:]),
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
