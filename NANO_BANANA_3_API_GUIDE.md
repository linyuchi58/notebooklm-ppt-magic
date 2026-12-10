# Gemini Nano Banana 3 Official API & Windows Path Reference (2026-12-10)

1. SDK & Model IDs:
   - Install: pip install -U google-genai pillow
   - Image Editing / Multi-Layer / Cutout / SVG Model ID: gemini-nano-banana-3
   - Slide Vision OCR & BBox Analysis Model ID: gemini-3.8-flash (returns normalized 0-1000 [ymin, xmin, ymax, xmax]; do NOT hardcode retired gemini-2.5-flash)

2. CRITICAL Parameter Ban List (Prevent HTTP 400):
   - NEVER pass temperature, top_p, top_k, seed, logprobs, or response_logprobs to gemini-nano-banana-3. Any of these causes HTTP 400 INVALID_ARGUMENT.
   - Always initialize Client with api_version="v1beta" and timeout=360_000 (ms):
     import base64
     from google import genai
     client = genai.Client(api_key=api_key, http_options={"api_version": "v1beta", "timeout": 360_000})

3. Workflow A - Multi-Layer Decomposition (3 to 6 aligned full-canvas PNGs):
   - Omit background or leave "auto" (do NOT set background="transparent" here or Layer 0 loses opaque fill).
   - Iterate through result.steps where step.type == "model_output" to save all returned PNGs (do not only read result.output_image). Layer 0 = clean inpainted background; Layers 1..N = full-canvas transparent RGBA foregrounds locked to original 16:9 coordinates.
   - Call example:
     result = client.interactions.create(
         model="gemini-nano-banana-3",
         input=[
             {"type": "text", "text": "Split this 16:9 presentation slide into separate clean layers: Layer 0 clean inpainted background with text and movable illustrations removed, and separate full-canvas transparent foreground layers aligned to original coordinates."},
             {"type": "image", "data": b64_slide_png, "mime_type": "image/png"}
         ],
         response_format={"type": "image", "mime_type": "image/png", "aspect_ratio": "16:9", "image_size": "2K"}
     )

4. Workflow B - Single Object Transparent Cutout:
   - response_format={"type": "image", "background": "transparent", "mime_type": "image/png", "image_size": "2K"}
   - Prompt: "Extract ONLY [object] isolated on a transparent background, preserving original 16:9 canvas position." (Never mention checkerboard or white background.)

5. Workflow C - Binary Hard Mask Inpainting:
   - Lossless PNG matching exact pixel dimensions of base image: White (255) = erase/inpaint, Black (0) = preserve 100% untouched.

6. Workflow D - Editable Layered SVG:
   - Single-turn request with generation_config={"image_config": {"task": "SVG_LAYERING"}} (no masks combined).

7. CRITICAL Windows Google Drive (G:\) & Traditional Chinese Path Rules:
   - Project path contains Traditional Chinese characters on Google Drive Desktop (G:\我的雲端硬碟\__可離線編輯\...).
   - NEVER create Python .venv or node_modules inside G:\ (Google Drive file-sync locking causes WinError 32 / symlink errors). Always create Python venv under %LOCALAPPDATA%\nb_ppt_magic_venvs\<module_name> while keeping all source code, requirements.txt, tests, and workspace files inside the G:\ project directory.
   - NEVER call cv2.imread() or cv2.imwrite() directly on Chinese file paths (OpenCV C++ ANSI fopen fails on Chinese paths in Windows). Always use Pillow (PIL.Image.open / save), pathlib.Path.read_bytes(), fitz.open(), or np.fromfile() + cv2.imdecode()/imencode(), and always specify encoding="utf-8" for all text/JSON/SVG files.