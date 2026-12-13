// warp_bench - measures D3D11 present-bound frame rate inside the PocketWin guest.
//
// Why: no Unity title exposes a frame counter, so "how fast does the guest render" had no number.
// This measures the cheapest honest thing - a windowed swap chain presented with vsync off, drawing
// a full-screen triangle plus a configurable number of extra draw calls per frame - and reports fps.
// It deliberately targets WARP when no hardware device is present, which is exactly the guest's
// situation (no GPU path: vulkan_kosmickrisc is stripped, d3dmetal-native is a stub).
//
// Usage:  warp_bench.exe [seconds] [drawsPerFrame]
// Output: one line to stdout, plus Z:\warpbench.txt when the share is writable
//         (falls back to C:\PocketWin\warpbench.txt).
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <d3d11.h>
#include <d3dcompiler.h>
#include <cstdio>
#include <string>

#pragma comment(lib, "d3d11.lib")
#pragma comment(lib, "dxgi.lib")
#pragma comment(lib, "d3dcompiler.lib")

static const char* kShader = R"(
struct VSOut { float4 pos : SV_Position; float2 uv : TEXCOORD0; };
VSOut VSMain(uint id : SV_VertexID) {
    VSOut o;
    float2 p = float2((id == 2) ? 3.0 : -1.0, (id == 1) ? 3.0 : -1.0);
    o.pos = float4(p, 0.0, 1.0);
    o.uv = p;
    return o;
}
float4 PSMain(VSOut i) : SV_Target {
    return float4(0.5 + 0.5 * sin(i.uv.x * 8.0), 0.5 + 0.5 * cos(i.uv.y * 8.0), 0.25, 1.0);
}
)";

static void WriteResult(const char* text) {
    // Prefer the share so the host can read the number without needing a console in the guest.
    const char* paths[] = { "Z:\\warpbench.txt", "C:\\PocketWin\\warpbench.txt" };
    for (const char* path : paths) {
        FILE* f = nullptr;
        if (fopen_s(&f, path, "w") == 0 && f) {
            fputs(text, f);
            fclose(f);
            return;
        }
    }
}

int main(int argc, char** argv) {
    double seconds = (argc > 1) ? atof(argv[1]) : 8.0;
    int drawsPerFrame = (argc > 2) ? atoi(argv[2]) : 64;
    if (seconds <= 0) seconds = 8.0;
    if (drawsPerFrame < 0) drawsPerFrame = 0;

    WNDCLASSA wc{};
    wc.lpfnWndProc = DefWindowProcA;
    wc.hInstance = GetModuleHandleA(nullptr);
    wc.lpszClassName = "warpbench";
    RegisterClassA(&wc);
    // A hidden window still gives a valid swap chain; Present cost is what we care about.
    HWND hwnd = CreateWindowExA(0, "warpbench", "warpbench", WS_OVERLAPPEDWINDOW,
                                0, 0, 1024, 768, nullptr, nullptr, wc.hInstance, nullptr);
    if (!hwnd) { WriteResult("error: CreateWindow failed\n"); return 1; }

    DXGI_SWAP_CHAIN_DESC scd{};
    scd.BufferCount = 2;
    scd.BufferDesc.Width = 1024;
    scd.BufferDesc.Height = 768;
    scd.BufferDesc.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
    scd.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
    scd.OutputWindow = hwnd;
    scd.SampleDesc.Count = 1;
    scd.Windowed = TRUE;
    scd.SwapEffect = DXGI_SWAP_EFFECT_DISCARD;

    ID3D11Device* device = nullptr;
    ID3D11DeviceContext* ctx = nullptr;
    IDXGISwapChain* swap = nullptr;
    D3D_FEATURE_LEVEL level{};
    D3D_FEATURE_LEVEL wanted[] = { D3D_FEATURE_LEVEL_11_0, D3D_FEATURE_LEVEL_10_1 };
    HRESULT hr = D3D11CreateDeviceAndSwapChain(
        nullptr, D3D_DRIVER_TYPE_WARP, nullptr, 0, wanted, 2, D3D11_SDK_VERSION,
        &scd, &swap, &device, &level, &ctx);
    const char* driver = "warp";
    if (FAILED(hr)) {
        // If a hardware device happens to exist (phone with a real GL path later), measure that too.
        hr = D3D11CreateDeviceAndSwapChain(
            nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, 0, wanted, 2, D3D11_SDK_VERSION,
            &scd, &swap, &device, &level, &ctx);
        driver = "hardware";
    }
    if (FAILED(hr)) {
        char buf[256];
        sprintf_s(buf, "error: D3D11CreateDeviceAndSwapChain failed hr=0x%08X\n", (unsigned)hr);
        WriteResult(buf);
        return 1;
    }

    ID3D11Texture2D* backBuffer = nullptr;
    swap->GetBuffer(0, __uuidof(ID3D11Texture2D), reinterpret_cast<void**>(&backBuffer));
    ID3D11RenderTargetView* rtv = nullptr;
    device->CreateRenderTargetView(backBuffer, nullptr, &rtv);
    ctx->OMSetRenderTargets(1, &rtv, nullptr);

    ID3DBlob* vsBlob = nullptr;
    ID3DBlob* psBlob = nullptr;
    ID3DBlob* err = nullptr;
    if (FAILED(D3DCompile(kShader, strlen(kShader), nullptr, nullptr, nullptr, "VSMain", "vs_4_0", 0, 0, &vsBlob, &err)) ||
        FAILED(D3DCompile(kShader, strlen(kShader), nullptr, nullptr, nullptr, "PSMain", "ps_4_0", 0, 0, &psBlob, &err))) {
        WriteResult("error: shader compile failed\n");
        return 1;
    }
    ID3D11VertexShader* vs = nullptr;
    ID3D11PixelShader* ps = nullptr;
    device->CreateVertexShader(vsBlob->GetBufferPointer(), vsBlob->GetBufferSize(), nullptr, &vs);
    device->CreatePixelShader(psBlob->GetBufferPointer(), psBlob->GetBufferSize(), nullptr, &ps);
    ctx->VSSetShader(vs, nullptr, 0);
    ctx->PSSetShader(ps, nullptr, 0);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);

    LARGE_INTEGER freq, start, now;
    QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&start);

    unsigned long long frames = 0;
    double elapsed = 0.0;
    while (true) {
        float clear[4] = { 0.0f, 0.0f, 0.0f, 1.0f };
        ctx->ClearRenderTargetView(rtv, clear);
        for (int i = 0; i < drawsPerFrame; ++i) {
            ctx->Draw(3, 0);
        }
        // vsync off: Present blocks only on the driver, so frames advanced per second is the metric.
        swap->Present(0, 0);
        ++frames;
        QueryPerformanceCounter(&now);
        elapsed = double(now.QuadPart - start.QuadPart) / double(freq.QuadPart);
        if (elapsed >= seconds) break;
    }

    double fps = frames / elapsed;
    char buf[512];
    const char* name = driver;
    sprintf_s(buf,
              "warp_bench driver=%s feature_level=0x%04X size=1024x768 draws_per_frame=%d "
              "frames=%llu seconds=%.2f fps=%.2f\n",
              name, (unsigned)level, drawsPerFrame, frames, elapsed, fps);
    printf("%s", buf);
    WriteResult(buf);

    if (rtv) rtv->Release();
    if (backBuffer) backBuffer->Release();
    if (vs) vs->Release();
    if (ps) ps->Release();
    if (vsBlob) vsBlob->Release();
    if (psBlob) psBlob->Release();
    if (swap) swap->Release();
    if (ctx) ctx->Release();
    if (device) device->Release();
    return 0;
}
