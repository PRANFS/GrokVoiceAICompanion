# Running See-Through on your own GPU machine

Custom characters (Path B) are split into animation layers by
[See-Through](https://github.com/shitagaki-lab/see-through). By default the app
calls the public Hugging Face Space
[`24yearsold/see-through-demo`](https://huggingface.co/spaces/24yearsold/see-through-demo),
which runs on ZeroGPU. A free account gets roughly one or two runs a day before
the daily GPU quota is used up.

The `self_hosted` provider calls a copy of the same Space that you run on your
own machine. The app talks to both through the same Gradio API (`/inference`),
so nothing else changes.

> **Not verified.** Nobody has run the Space's `app.py` outside Hugging Face for
> this project. It imports the `spaces` package for its `@spaces.GPU`
> decorator. That decorator is meant to have no effect outside ZeroGPU, but
> whether the whole app starts and produces the same PSD on a normal CUDA
> machine has not been tested. Treat the steps below as a starting point, not
> a recipe that is known to work. See "If it does not start" at the end.

## What you need

- An NVIDIA GPU with at least **8 GB** of VRAM. 12 to 16 GB is needed for the
  default (non-quantised) settings. See-Through repaints hidden parts of every
  layer with an SDXL-based model and estimates depth with Marigold, so this is
  real diffusion inference, not a light model. The laptop GPU this app was
  developed on (GeForce MX250, 2 GB) is far too small: "self-hosted" means a
  separate GPU machine on your network.
- **Linux is preferred.** Windows works with open issues upstream (#11, #32,
  #52 on the See-Through repository: CPU offload is about 10 times slower and
  the NF4 script crashes).
- Python 3.12 (through conda), PyTorch 2.8 with CUDA 12.8, and about 20 GB of
  free disk for the weights.
- The two machines must reach each other over the network. The Gradio server
  has no authentication; only run it on a network you trust.

## Steps

1. Create an environment:

   ```bash
   conda create -n seethrough python=3.12 -y
   conda activate seethrough
   ```

2. Get the Space's code (it is a git repository on Hugging Face):

   ```bash
   git clone https://huggingface.co/spaces/24yearsold/see-through-demo
   cd see-through-demo
   ```

   To keep a known version, note the commit (`git rev-parse HEAD`) and stay on
   it. The Space can change at any time.

3. Install its requirements. Install a CUDA build of PyTorch first if the
   requirements file does not pin one for your platform:

   ```bash
   pip install -r requirements.txt
   ```

   The first run downloads the model weights from Hugging Face
   (`layerdifforg/seethroughv0.0.2_layerdiff3d` and
   `layerdifforg/seethroughv0.0.1_marigold`).

4. Start the app so that other machines can reach it:

   ```bash
   GRADIO_SERVER_NAME=0.0.0.0 GRADIO_SERVER_PORT=7860 python app.py
   ```

5. From the machine that runs this app, check that the API is there:

   ```bash
   curl http://<gpu-host>:7860/gradio_api/info
   ```

   The JSON must list the named endpoint `/inference` with the parameters
   `image`, `resolution`, `seed` and `tblr_split`, returning a file
   (`download_layered_psd`) and a gallery (`separated_layers`). This is the
   shape recorded from the public Space on 2026-12-10. If the names differ, the
   app's `app/decomposer.py` will not work with it.

6. Point the app at it. In this app's `.env`:

   ```ini
   SEETHROUGH_URL=http://<gpu-host>:7860
   # Optional: the resolution sent to your server (default 1280).
   SEETHROUGH_RESOLUTION_SELF=1280
   ```

   Restart the app. `GET /characters/providers` should now report
   `"self_hosted": {"configured": true}`, and the Create Character dialog
   offers your server as the layer-separation provider.

## How the app uses it

- The app sends the chosen portrait to `/inference` with
  `resolution=SEETHROUGH_RESOLUTION_SELF`, `seed=42`, `tblr_split=false`, then
  downloads only the layered PSD (not the 24 preview images). The PSD must be
  a standard PSD (`8BPS`, version 1) of at most 128 MB.
- The Hugging Face token (`HF_TOKEN`) is never sent to a self-hosted server.
- `SEETHROUGH_TIMEOUT_S` (default 900) limits each run, queue time included.
  The public Space warns that resolutions above 768 may time out on ZeroGPU;
  on your own GPU there is no 120-second cap, so the default of 1280 is fine
  if the card has the memory for it.
- Only one character is decomposed at a time.

## Licence note

See-Through's code is Apache-2.0. Its weights are under OpenRAIL++: personal
use is fine, but if you offer the decomposer to other people you must pass the
use restrictions on to them.

## If it does not start

The Space's `app.py` is written for ZeroGPU. If it fails outside Hugging Face
(for example because of the `spaces` import or the GPU decorator), the fallback
is a small Gradio wrapper around the See-Through repository's own
`inference_psd.py` that exposes an endpoint with the same name, parameters and
return values as above. That wrapper is out of scope until someone has the
hardware to need it.
