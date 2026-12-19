# PocketWin Wi-Fi GPU Bridge

Streams GPU-rendered game frames and relays input between your **Windows PC GPU** (e.g. `NVIDIA GeForce RTX 2060`) and **PocketWin on iPhone** over Wi-Fi/Tailscale using the lightweight `PWG1` binary TCP protocol.

## Run on Windows PC
```powershell
python wifi-gpu-bridge/gpu_bridge_server.py --game "G:\XLibrary\Post Nut Calamity\v0.4.2\Post Nut Calamity.exe"
```
- LAN endpoint printed on startup (e.g., `192.168.0.11:9777` or Tailscale IP `100.x.x.x:9777`).
- In **PocketWin on iPhone**, open **Setup** → **Wi-Fi GPU Bridge**, enter your PC's IP & port (`9777`), tap **Connect**, and launch the game.
- All game textures, shaders, and VRAM stay on your PC's GPU instead of the iPhone's ~1.5 GB jetsam budget.

## Run Tests
```powershell
python -m pytest wifi-gpu-bridge/test_gpu_bridge.py -v
```
