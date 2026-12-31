# Running Grok Film Engine Locally on an NVIDIA RTX PC (Zero API Cost)

Once you have an NVIDIA RTX PC, Grok Film Engine can write scripts offline (with the built-in **Directing Brain**) and generate every portrait, video clip, voice, and subtitle right on your own graphics card — **$0 per film**.

---

## 1. What PC / Graphics Card to Buy

- **Minimum VRAM:** **12 GB NVIDIA RTX** (e.g. RTX 3060 12 GB, RTX 4070 12 GB) — runs FLUX.1-schnell FP8 for faces + **Wan 2.2 TI2V-5B** for 9:16 video clips.
- **Recommended VRAM:** **16 GB to 24 GB NVIDIA RTX** (e.g. RTX 4070 Ti Super 16 GB, RTX 4080 16 GB, RTX 5070 Ti 16 GB, RTX 3090/4090 24 GB) — unlocks **Wan 2.2 14B (FP8)** for noticeably sharper cinema motion and face consistency.
- **System RAM:** 32 GB recommended (16 GB minimum).
- **Storage:** At least 100 GB free on an SSD for the AI model files.

---

## 2. Step-by-Step Setup on Windows

### Step 1: Install the Latest NVIDIA Driver
1. Download and install the latest **NVIDIA Studio Driver** (or Game Ready Driver) from [nvidia.com/drivers](https://www.nvidia.com/drivers).
2. Restart your PC.

### Step 2: Install ComfyUI Portable
1. Download the official **ComfyUI Windows Portable (NVIDIA)** release from [github.com/comfyanonymous/ComfyUI/releases](https://github.com/comfyanonymous/ComfyUI/releases).
2. Extract it to a simple folder like `C:\ComfyUI_windows_portable\`.
3. Double-click `run_nvidia_gpu.bat` once to confirm it opens `http://127.0.0.1:8188` in your browser.

### Step 3: Download the Model Files
Place each file in the matching folder inside `C:\ComfyUI_windows_portable\ComfyUI\models\`:

| Purpose | Model File | Put Inside Folder |
|---|---|---|
| Cast & Place Portraits | `flux1-schnell-fp8.safetensors` | `models\checkpoints\` |
| Video (8–12 GB VRAM) | `wan2.2_ti2v_5B_fp16.safetensors` + `wan2.2_vae.safetensors` | `models\diffusion_models\` & `models\vae\` |
| Video (16–24 GB VRAM) | `wan2.2_i2v_high_noise_14B_fp8_scaled.safetensors` + `wan_2.1_vae.safetensors` | `models\diffusion_models\` & `models\vae\` |
| Wan Text Encoder | `umt5_xxl_fp8_e4m3fn_scaled.safetensors` | `models\text_encoders\` |

### Step 4: Install Custom Nodes (via ComfyUI Manager)
Install these 2 custom nodes in ComfyUI Manager and restart ComfyUI:
1. **ComfyUI-VideoHelperSuite** (for `VHS_VideoCombine`, `VHS_LoadVideo`, `VHS_LoadAudio`) — *required*
2. **ComfyUI-LatentSyncWrapper** (for LatentSync 1.6 lip-sync on dialogue shots) — *optional; if skipped, the engine still works and muxes local voice audio cleanly*

### Step 5: Install Local Voices & Subtitles (Optional, Free)
In PowerShell inside your `Grok Film Engine` folder:
```powershell
py -m pip install faster-whisper kokoro soundfile
```
- **Kokoro** gives each character a fixed offline voice.
- **faster-whisper** times your white outlined subtitles automatically and runs dialogue QC.

---

## 3. Switch Grok Film Engine to Local RTX Mode

Open `config.default.json` inside `C:\Users\okpar\Desktop\Grok Film Engine\` and set:
```json
"writer": {
  "provider": "brain"
},
"generation": {
  "provider": "local_rtx",
  "concurrency": 1
},
"local_rtx": {
  "comfyui_url": "http://127.0.0.1:8188",
  "vram_tier": "16gb",
  "enable_local_tts": true,
  "enable_lipsync": true
}
```
Set `"vram_tier"` to `"8gb"`, `"12gb"`, `"16gb"`, or `"24gb"` to match your GPU. (Keep `"concurrency": 1` for local GPU generation so ComfyUI runs one clip at a time smoothly.)

---

## 4. Your First Local Test

1. Start ComfyUI (`run_nvidia_gpu.bat`) and wait until `http://127.0.0.1:8188` is ready.
2. Double-click **Start Grok Film Engine.bat** on your Desktop.
3. Choose **"Let the brain write it"**, pick a genre (e.g. *Hidden Identity*), uncheck Mock mode, and click **Create & Generate Cast**.
4. Approve the generated portraits, then click **Approve Cast & Shoot Film**. Your RTX GPU renders every shot, adds subtitles, the hook box, and the *Untold Lives* cinematic outro — completely offline.
