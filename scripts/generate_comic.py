#!/usr/bin/env python3
"""End-to-end comic generator: prompt -> REAL Pollinations art -> printable HTML.

This is the entry point of the skill. It does the actual image generation;
build_comic.py only assembles the finished panels into offline HTML.

Usage:
    python generate_comic.py --story story.json --out comic.html [--model flux]

story.json:
{
  "title": "The Great Sandwich Heist",
  "style": "bold black comic ink outlines, high contrast cel shading",
  "panels": [
    {
      "prompt": "an orange tabby cat on a kitchen counter at 3am, determined",
      "speech": "I have a plan.",
      "caption": "Elsewhere, a cat had a plan."
    }
  ]
}

Each panel's `prompt` is sent to Pollinations and the returned image is saved
next to the output HTML and base64-embedded into it. No API key is required
for the public endpoint; if POLLINATIONS_API_KEY (or a ~/.pollinations/
credentials.json apiKey) is present, it is used for higher rate limits.

The public endpoint is rate limited to 1 image / 45 s per IP. This script
respects that automatically: on a 402 FREE_LIMIT it sleeps for the reported
retry period and retries, so a whole comic just works without a key.
"""
import argparse
import base64
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

PUBLIC_IMAGE_ENDPOINT = "https://image.pollinations.ai/prompt/"
KEYED_IMAGE_ENDPOINT = "https://gen.pollinations.ai/image/"
DEFAULT_MODEL = "flux"


def find_api_key():
    """Return a Pollinations key if one is available locally, else None.

    Never prints or writes the key. The public endpoint works without one.
    """
    key = os.environ.get("POLLINATIONS_API_KEY")
    if key:
        return key
    path = os.path.expanduser("~/.pollinations/credentials.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f).get("apiKey")
    except (OSError, ValueError, AttributeError):
        return None


def sleep_from_retry(body, default=46):
    """Parse the retry-after hint from a 402 FREE_LIMIT response.

    Real message: 'Free limit reached: 1 image every 45 seconds per IP.
    Retry after 36s, ...' — prefer the explicit 'Retry after Ns', then the
    'every N seconds' window. Never grab a stray digit like the '1 image'.
    """
    import re
    try:
        data = json.loads(body)
        msg = data.get("error", {}).get("message", "")
    except (ValueError, AttributeError):
        return default
    m = re.search(r"[Rr]etry after\s+(\d+)\s*s", msg)
    if m:
        return min(int(m.group(1)) + 3, 120)
    m = re.search(r"every\s+(\d+)\s*second", msg)
    if m:
        return min(int(m.group(1)) + 3, 120)
    return default


def generate_image(prompt, out_path, model=DEFAULT_MODEL, width=768, height=480,
                   key=None, seed=None, max_retries=12, verbose=True):
    """Generate one REAL image with Pollinations and save it to out_path.

    Returns the saved path. Retries on FREE_LIMIT / 429 with backoff.
    """
    q = urllib.parse.quote(prompt)
    if key:
        url = "{}{}?width={}&height={}&model={}&nologo=true".format(
            KEYED_IMAGE_ENDPOINT, q, width, height, urllib.parse.quote(model))
    else:
        url = "{}{}?width={}&height={}&model={}&nologo=true".format(
            PUBLIC_IMAGE_ENDPOINT, q, width, height, urllib.parse.quote(model))
    if seed is not None:
        url += "&seed={}".format(seed)

    for attempt in range(max_retries):
        req = urllib.request.Request(url, headers={"User-Agent": "pollinations-comic/1.0"})
        if key:
            req.add_header("Authorization", "Bearer " + key)
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = resp.read()
            if not data.startswith(b"\xff\xd8") and not data.startswith(b"\x89PNG"):
                raise ValueError("response is not an image: " + data[:120].decode("utf-8", "replace"))
            with open(out_path, "wb") as f:
                f.write(data)
            if verbose:
                print("  generated {} ({} bytes)".format(out_path, len(data)))
            return out_path
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            if e.code in (402, 429, 503):
                delay = sleep_from_retry(body)
                if verbose:
                    print("  rate limited, waiting {}s (attempt {}/{})".format(
                        delay, attempt + 1, max_retries))
                time.sleep(delay)
                continue
            raise RuntimeError("HTTP {} from Pollinations: {}".format(e.code, body[:300]))
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < max_retries - 1:
                if verbose:
                    print("  network error, retrying: {}".format(e)[:120])
                time.sleep(5)
                continue
            raise
    raise RuntimeError("could not generate image after {} retries".format(max_retries))


def embed(path):
    if not path or not os.path.isfile(path):
        return ""
    with open(path, "rb") as f:
        data = f.read()
    mime = mimetypes.guess_type(path)[0] or "image/jpeg"
    return "data:{};base64,{}".format(mime, base64.b64encode(data).decode("ascii"))


# Inline the assembly CSS/JS from build_comic.py so this single script can run standalone.
from build_comic import build as assemble_html  # noqa: E402  (same scripts/ folder)


def main():
    ap = argparse.ArgumentParser(description="Generate a comic with real Pollinations art")
    ap.add_argument("--story", required=True, help="path to story.json")
    ap.add_argument("--out", required=True, help="output HTML path")
    ap.add_argument("--model", default=DEFAULT_MODEL, help="Pollinations image model (default: flux)")
    ap.add_argument("--width", type=int, default=768)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--no-key", action="store_true", help="ignore any local API key")
    ap.add_argument("--reuse", action="store_true",
                    help="reuse panel images already on disk (skip generation)")
    args = ap.parse_args()

    with open(args.story, encoding="utf-8") as f:
        story = json.load(f)
    panels = story.get("panels", [])
    if not panels:
        print("story.json has no panels", file=sys.stderr)
        sys.exit(2)

    key = None if args.no_key else find_api_key()
    print("Using {} (model={}, {} panels)".format(
        "API key" if key else "public endpoint (free)", args.model, len(panels)))
    print("Generating REAL images with Pollinations. The free endpoint allows 1 image / 45s;")
    print("this script waits automatically, so no key is required.")

    out_dir = os.path.dirname(os.path.abspath(args.out))
    os.makedirs(out_dir, exist_ok=True)
    panel_dir = os.path.join(out_dir, "panels")
    os.makedirs(panel_dir, exist_ok=True)

    style = story.get("style", "")
    for i, panel in enumerate(panels, 1):
        prompt = panel.get("prompt") or panel.get("image_prompt") or panel.get("description")
        if not prompt:
            print("panel {} has no 'prompt'; using title as fallback".format(i))
            prompt = "comic panel " + str(i)
        if style:
            prompt = prompt.rstrip(",.") + ", " + style
        prompt += ", no text, no speech bubble, no watermark"
        path = os.path.join(panel_dir, "panel{}.jpg".format(i))
        print("Panel {}/{}: {}".format(i, len(panels), prompt[:80]))
        reusable = (args.reuse and os.path.isfile(path)
                    and os.path.getsize(path) > 2000
                    and open(path, "rb").read(2) == b"\xff\xd8")
        if reusable:
            print("  reusing existing {}".format(path))
        else:
            generate_image(prompt, path, model=args.model, width=args.width,
                           height=args.height, key=key, seed=1000 + i)
        panel["image"] = path  # build_comic base64-embeds it

    html = assemble_html(story)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(html)
    print("Wrote {} ({} bytes, {} real generated panels)".format(
        args.out, len(html), len(panels)))
    print("Credits: Made with pollinations.ai")


if __name__ == "__main__":
    main()
