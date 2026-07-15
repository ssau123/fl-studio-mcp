# fl-studio-mcp installer (Windows)
# Copies the FL-side scripts into FL Studio's settings folders, stamps the
# bridge directory path into them, and prints the remaining manual steps
# (loopMIDI ports, FL MIDI settings, MCP client registration).

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot

# 1. Locate FL Studio's user settings folder
$flSettings = Join-Path ([Environment]::GetFolderPath("MyDocuments")) "Image-Line\FL Studio\Settings"
if (-not (Test-Path $flSettings)) {
    Write-Host "ERROR: '$flSettings' not found. Has FL Studio been run at least once on this machine?" -ForegroundColor Red
    exit 1
}

# 2. Create the bridge + snapshot directories
# Two bridge dirs — the FL-side sandboxes are disjoint: the piano roll script
# can only touch "Piano roll scripts", the controller script can only touch
# its own folder under "Hardware".
$bridgeDir = Join-Path $flSettings "Piano roll scripts\flmcp-bridge"
New-Item -ItemType Directory -Force $bridgeDir | Out-Null
New-Item -ItemType Directory -Force (Join-Path $env:LOCALAPPDATA "flmcp\snapshots") | Out-Null
Write-Host "[ok] Bridge dir: $bridgeDir"

# FL rejects scripts with a UTF-8 BOM (and PS 5.1's Get-Content/Set-Content
# mis-handle UTF-8 without one), so read/write via .NET with BOM-less UTF-8.
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

# 3. Copy the controller script, stamping in its own dir as its bridge dir
$hwDir = Join-Path $flSettings "Hardware\FLMCP"
New-Item -ItemType Directory -Force $hwDir | Out-Null
$controller = [System.IO.File]::ReadAllText((Join-Path $repo "fl\hardware\FLMCP\device_FLMCP.py"), [System.Text.Encoding]::UTF8)
$controller = $controller.Replace("__FLMCP_CONTROLLER_DIR__", $hwDir)
[System.IO.File]::WriteAllText((Join-Path $hwDir "device_FLMCP.py"), $controller, $utf8NoBom)
Write-Host "[ok] Controller script -> $hwDir\device_FLMCP.py"

# 4. Copy the piano roll script, stamping in the bridge dir
$prDir = Join-Path $flSettings "Piano roll scripts"
New-Item -ItemType Directory -Force $prDir | Out-Null
$prScript = [System.IO.File]::ReadAllText((Join-Path $repo "fl\pianoroll\FLMCP Bridge.pyscript"), [System.Text.Encoding]::UTF8)
$prScript = $prScript.Replace("__FLMCP_BRIDGE_DIR__", $bridgeDir)
[System.IO.File]::WriteAllText((Join-Path $prDir "FLMCP Bridge.pyscript"), $prScript, $utf8NoBom)
Write-Host "[ok] Piano roll script -> $prDir\FLMCP Bridge.pyscript"

# 5. Check loopMIDI
$loopMidi = Get-Process loopMIDI -ErrorAction SilentlyContinue
if ($loopMidi) {
    Write-Host "[ok] loopMIDI is running"
} else {
    Write-Host "[!!] loopMIDI is not running. Install it from https://www.tobias-erichsen.de/software/loopmidi.html" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "Manual steps remaining" -ForegroundColor Cyan
Write-Host "----------------------"
Write-Host "1. In loopMIDI, create two ports with EXACTLY these names:"
Write-Host "     FLMCP Cmd"
Write-Host "     FLMCP Ack"
Write-Host "2. Install Python deps:  pip install -e `"$repo`"  (or: uv sync)"
Write-Host "3. In FL Studio: Options > MIDI settings"
Write-Host "     - Input  'FLMCP Cmd': enable, controller type 'FLMCP', set a port number (e.g. 10)"
Write-Host "     - Output 'FLMCP Ack': enable, same port number"
Write-Host "4. Register the MCP server with Claude Code:"
Write-Host "     claude mcp add fl-studio -- python -m server.main"
Write-Host "   (run from $repo, or use an absolute --directory / cwd in your client config)"
Write-Host "   Claude Desktop (claude_desktop_config.json):"
Write-Host "     `"fl-studio`": { `"command`": `"python`", `"args`": [`"-m`", `"server.main`"], `"cwd`": `"$repo`" }"
Write-Host "5. Once per FL session: open any piano roll, run Tools > Scripting > FLMCP Bridge"
Write-Host "   (arms the script so the server can re-trigger it with Ctrl+Alt+Y)."
Write-Host ""
Write-Host "Then ask Claude to run the 'ping' tool - everything should report ok."
