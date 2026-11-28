# mediaMaster: build, test and install on Docker Desktop (Windows).
# Started by test-and-install.cmd. Windows PowerShell 5.1 or PowerShell 7.
#
#   1. Facts: Docker Desktop, drives D: and J:, port 8642.
#   2. Build the image mediamaster:latest from this project.
#   3. Test it in a throwaway container on generated fixtures only (never your media):
#      who it runs as, ffmpeg, memory, the whole sort flow on a Windows folder
#      (D:\mediaMaster\.docker-test), thumbnails, playback, undo, a restart.
#   4. Live check (information only): the metadata services that need no key, from this PC.
#   5. Install: only when every test passed. Starts the container "mediamaster" with J:\ as
#      /data and preview mode on (nothing moves until you say so), then opens the web page.
#
# Everything is written to install\logs\docker-test.log. The last line of
# install\logs\docker-test.result says PASS or FAIL.
#
# Options: -SkipLive (no live check), -NoInstall (test only), -KeepTestData.

param([switch]$SkipLive, [switch]$NoInstall, [switch]$KeepTestData)

$ErrorActionPreference = 'Continue'
$Here = $PSScriptRoot
$Root = Split-Path -Parent $Here
$Logs = Join-Path $Here 'logs'
New-Item -ItemType Directory -Force -Path $Logs | Out-Null
$Log = Join-Path $Logs 'docker-test.log'
$ResultFile = Join-Path $Logs 'docker-test.result'
$Utf8 = New-Object System.Text.UTF8Encoding $false
[System.IO.File]::WriteAllText($Log, '', $Utf8)
[System.IO.File]::WriteAllText($ResultFile, "RUNNING since $((Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'))`r`n", $Utf8)

$script:Pass = 0
$script:Fail = 0
$script:Problems = New-Object System.Collections.Generic.List[string]

function Log([string]$Text, [string]$Color = '') {
    $line = "{0}  {1}" -f (Get-Date).ToString('HH:mm:ss'), $Text
    if ($Color) { Write-Host $line -ForegroundColor $Color } else { Write-Host $line }
    [System.IO.File]::AppendAllText($Log, $line + "`r`n", $Utf8)
}
function Section([string]$Title) { Log ''; Log "==== $Title ====" 'Cyan' }
function Result([bool]$Ok, [string]$Text) {
    if ($Ok) { $script:Pass++; Log "PASS  $Text" 'Green' }
    else { $script:Fail++; $script:Problems.Add($Text); Log "FAIL  $Text" 'Red' }
}
function Info([string]$Text) { Log "INFO  $Text" 'Gray' }

# Runs a native command through cmd so stderr is merged before PowerShell sees it (no
# ErrorRecords in Windows PowerShell 5.1), streams every line to the screen and the log.
# Returns the exit code. -Quiet keeps the lines out of the screen (still logged).
function Run([string]$CommandLine, [switch]$Quiet) {
    [System.IO.File]::AppendAllText($Log, "      > $CommandLine`r`n", $Utf8)
    & cmd.exe /d /c "$CommandLine 2>&1" | ForEach-Object {
        $l = "$_"
        [System.IO.File]::AppendAllText($Log, "      | $l`r`n", $Utf8)
        if (-not $Quiet) { Write-Host "      | $l" -ForegroundColor DarkGray }
    }
    return $LASTEXITCODE
}
# Runs a native command and returns its output as one string (also logged).
function Capture([string]$CommandLine) {
    $out = & cmd.exe /d /c "$CommandLine 2>&1" | Out-String
    [System.IO.File]::AppendAllText($Log, "      > $CommandLine`r`n      | " + ($out.TrimEnd() -replace "`n", "`n      | ") + "`r`n", $Utf8)
    return $out.Trim()
}
# Runs the smoke test inside a container and counts its PASS / FAIL lines.
function Smoke([string]$Container, [string]$Phase) {
    $before = $script:Fail
    & cmd.exe /d /c "docker exec $Container python /repo/tools/docker/smoke.py $Phase 2>&1" | ForEach-Object {
        $l = "$_"
        if ($l -match '^PASS  (.*)$') { Result $true $Matches[1] }
        elseif ($l -match '^FAIL  (.*)$') { Result $false $Matches[1] }
        elseif ($l -match '^INFO  (.*)$') { Info $Matches[1] }
        elseif ($l -match '^SMOKE ') { Log "      $l" }
        elseif ($l.Trim()) { Log "      | $l" 'DarkGray' }
    }
    $code = $LASTEXITCODE
    if ($code -ne 0 -and $script:Fail -eq $before) { Result $false "smoke test '$Phase' ended with exit code $code" }
}
function Wait-Healthy([string]$Container, [int]$Seconds) {
    $end = (Get-Date).AddSeconds($Seconds)
    $state = ''
    while ((Get-Date) -lt $end) {
        $state = (& cmd.exe /d /c "docker inspect --format ""{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}"" $Container 2>&1" | Out-String).Trim()
        if ($state -match 'healthy$' -and $state -notmatch 'unhealthy') { return $state }
        if ($state -match '^(exited|dead)') { return $state }
        Start-Sleep -Seconds 2
    }
    return $state
}
function Http-Get([string]$Url) {
    try {
        $r = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 10
        return @{ Code = [int]$r.StatusCode; Body = $r.Content }
    } catch {
        $code = 0
        if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
        return @{ Code = $code; Body = "$($_.Exception.Message)" }
    }
}
function Finish([string]$Note) {
    Section 'Result'
    $verdict = if ($script:Fail -eq 0) { 'PASS' } else { 'FAIL' }
    Log ("RESULT: {0}: {1} passed, {2} failed. {3}" -f $verdict, $script:Pass, $script:Fail, $Note) $(if ($verdict -eq 'PASS') { 'Green' } else { 'Red' })
    foreach ($p in $script:Problems) { Log "  failed: $p" 'Red' }
    $text = "RESULT: $verdict`: $($script:Pass) passed, $($script:Fail) failed. $Note`r`n"
    foreach ($p in $script:Problems) { $text += "failed: $p`r`n" }
    $text += "finished $((Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'))`r`n"
    [System.IO.File]::WriteAllText($ResultFile, $text, $Utf8)
    Log "Full log: $Log"
    exit $(if ($verdict -eq 'PASS') { 0 } else { 1 })
}

$started = Get-Date
Log "mediaMaster Docker Desktop test, started $($started.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')) (UTC)"
Log "Project folder: $Root"

# ---- 1. facts ------------------------------------------------------------------------------
Section '1. Docker Desktop, drives and port'
Info ("Windows: {0} | PowerShell {1}" -f [System.Environment]::OSVersion.VersionString, $PSVersionTable.PSVersion)
$ver = Capture 'docker version --format "client {{.Client.Version}} | server {{.Server.Version}} {{.Server.Os}}/{{.Server.Arch}}"'
$dockerOk = ($LASTEXITCODE -eq 0) -and ($ver -match 'server \d')
Result $dockerOk "Docker Desktop answers ($ver)"
if (-not $dockerOk) {
    Log 'Docker Desktop is not running or not installed. Start Docker Desktop, wait until it says "Engine running", then run this again.' 'Yellow'
    Finish 'Docker Desktop was not reachable; nothing was built.'
}
Info ("Docker: " + (Capture 'docker info --format "{{.OperatingSystem}} | {{.KernelVersion}} | {{.NCPU}} CPUs | {{.MemTotal}} bytes RAM | storage {{.Driver}}"'))
$composeVer = Capture 'docker compose version --short'
Result ($LASTEXITCODE -eq 0) "docker compose available ($composeVer)"
foreach ($d in 'D', 'J') {
    try {
        $di = New-Object System.IO.DriveInfo $d
        if ($di.IsReady) {
            Info ("Drive {0}: {1}, {2}, {3:N0} GB free of {4:N0} GB" -f $d, $di.DriveFormat, $di.DriveType, ($di.AvailableFreeSpace / 1GB), ($di.TotalSize / 1GB))
            if ($d -eq 'J' -and $di.DriveFormat -ne 'NTFS') {
                Log "  NOTE: J: is $($di.DriveFormat), not NTFS. Instant moves need hard links or a safe rename; the install check below tests J: itself." 'Yellow'
            }
            if ($d -eq 'J' -and $di.DriveType -eq 'Network') {
                Log '  NOTE: J: is a network drive. Docker Desktop cannot mount mapped network drives; the install will likely fail.' 'Yellow'
            }
        } else { Info "Drive ${d}: not ready" }
    } catch { Info "Drive ${d}: $($_.Exception.Message)" }
}
$existing = Capture 'docker ps -a --filter "name=^/mediamaster$" --format "{{.Names}} {{.Status}}"'
if ($existing) { Info "A container named mediamaster already exists: $existing" }
$portFree = $true
try {
    $l = New-Object System.Net.Sockets.TcpListener ([System.Net.IPAddress]::Loopback), 8642
    $l.Start(); $l.Stop()
} catch { $portFree = $false }
if (-not $portFree -and -not $existing) { Info 'Port 8642 is in use by another program; the install step will fail until it is free.' }

# ---- 2. build ------------------------------------------------------------------------------
Section '2. Build the image'
$t0 = Get-Date
$code = Run "docker build --progress=plain -t mediamaster:latest `"$Root`""
$secs = [int]((Get-Date) - $t0).TotalSeconds
Result ($code -eq 0) "image mediamaster:latest built ($secs s)"
if ($code -ne 0) { Finish 'The image did not build; see the build output above in the log.' }
$size = [double](Capture 'docker image inspect mediamaster:latest --format "{{.Size}}"')
$mb = [math]::Round($size / 1MB)
Result ($mb -le 400) "image size $mb MB (target 400 MB or less, SPEC 3.1)"
Info ("image: " + (Capture 'docker image inspect mediamaster:latest --format "user={{.Config.User}} entrypoint={{.Config.Entrypoint}} cmd={{.Config.Cmd}} healthcheck={{if .Config.Healthcheck}}yes{{else}}no{{end}} volumes={{.Config.Volumes}}"'))

# ---- 3. container test on generated fixtures ---------------------------------------------------
Section '3. Container test (generated fixtures in D:\mediaMaster\.docker-test, never your media)'
$TestDir = Join-Path $Root '.docker-test'
$TestData = Join-Path $TestDir 'data'
Run 'docker rm -f -v mm-test' -Quiet | Out-Null
Run 'docker volume rm -f mm-test-config' -Quiet | Out-Null
if (Test-Path $TestDir) { Remove-Item -Recurse -Force $TestDir -ErrorAction SilentlyContinue }
New-Item -ItemType Directory -Force -Path $TestData | Out-Null
$tools = Join-Path $Root 'tools'
$tests = Join-Path $Root 'tests'
# Offline: every outside address goes to a closed port; the app's metadata comes from a local
# stand-in for TMDB and TVmaze that the smoke test starts inside the container.
$runArgs = @(
    'run -d --name mm-test -p 127.0.0.1:18642:8642',
    '-e PUID=1000 -e PGID=1000 -e UMASK=002 -e MEDIAMASTER_SMOKE_TEST=1 -e MEDIAMASTER_DATASETS_AUTO=false',
    '-e MEDIAMASTER_TMDB_API_KEY=test-key -e MEDIAMASTER_TMDB_BASE_URL=http://127.0.0.1:18765/tmdb/3',
    '-e MEDIAMASTER_TVMAZE_BASE_URL=http://127.0.0.1:18765/tvmaze',
    '-e HTTP_PROXY=http://127.0.0.1:9 -e HTTPS_PROXY=http://127.0.0.1:9 -e NO_PROXY=127.0.0.1,localhost',
    '-v mm-test-config:/config',
    "-v `"${TestData}:/data`"",
    "-v `"${tools}:/repo/tools:ro`" -v `"${tests}:/repo/tests:ro`"",
    'mediamaster:latest'
) -join ' '
$code = Run "docker $runArgs"
Result ($code -eq 0) 'test container started (Windows folder as /data, Docker volume as /config)'
if ($code -eq 0) {
    $state = Wait-Healthy 'mm-test' 120
    Result ($state -eq 'running healthy') "Docker reports the container healthy (healthcheck): $state"
    $h = Http-Get 'http://127.0.0.1:18642/api/v1/health'
    Result ($h.Code -eq 200) "web port reachable from Windows (HTTP $($h.Code))"
    $p = Http-Get 'http://127.0.0.1:18642/settings'
    Result (($p.Code -eq 200) -and ($p.Body -match 'id="root"')) "the web page loads from Windows (HTTP $($p.Code))"

    Smoke 'mm-test' 'main'

    $t0 = Get-Date
    $code = Run 'docker restart mm-test' -Quiet
    $secs = [math]::Round(((Get-Date) - $t0).TotalSeconds, 1)
    Result (($code -eq 0) -and ($secs -lt 10)) "restart took $secs s (a clean stop is well under Docker's 10 s limit)"
    $state = Wait-Healthy 'mm-test' 120
    Result ($state -eq 'running healthy') "healthy again after the restart: $state"
    Smoke 'mm-test' 'after-restart'
    Info ("container memory: " + (Capture 'docker stats --no-stream --format "{{.MemUsage}} | CPU {{.CPUPerc}} | PIDs {{.PIDs}}" mm-test'))
}
Run 'docker logs --tail 400 mm-test' -Quiet | Out-Null
Run 'docker rm -f -v mm-test' -Quiet | Out-Null
Run 'docker volume rm -f mm-test-config' -Quiet | Out-Null
if (-not $KeepTestData -and (Test-Path (Join-Path $TestData 'smoke\tree\.mediamaster-fixtures'))) {
    Remove-Item -Recurse -Force $TestDir -ErrorAction SilentlyContinue
    Info 'test folder D:\mediaMaster\.docker-test removed (generated fixtures only)'
} elseif (Test-Path $TestDir) { Info "test folder kept: $TestDir" }

# ---- 4. live check (information only) -----------------------------------------------------------
if (-not $SkipLive) {
    Section '4. Live check from this PC (information only, never fails the run)'
    Run 'docker rm -f -v mm-live' -Quiet | Out-Null
    Run 'docker volume rm -f mm-live-config' -Quiet | Out-Null
    $code = Run ("docker run -d --name mm-live -e PUID=1000 -e PGID=1000 -e MEDIAMASTER_SMOKE_TEST=1 " +
                 "-e MEDIAMASTER_DATASETS_AUTO=false -v mm-live-config:/config -v `"${tools}:/repo/tools:ro`" " +
                 "-v `"${tests}:/repo/tests:ro`" mediamaster:latest") -Quiet
    if ($code -eq 0) {
        $state = Wait-Healthy 'mm-live' 120
        Info "live container: $state"
        & cmd.exe /d /c "docker exec mm-live python /repo/tools/docker/smoke.py live 2>&1" | ForEach-Object {
            $l = "$_"
            if ($l -match '^(INFO|PASS|FAIL)  (.*)$') { Info $Matches[2] } elseif ($l.Trim()) { Log "      | $l" 'DarkGray' }
        }
    } else { Info 'live container did not start' }
    Run 'docker rm -f -v mm-live' -Quiet | Out-Null
    Run 'docker volume rm -f mm-live-config' -Quiet | Out-Null
}

if ($script:Fail -gt 0) { Finish 'Not installed: fix the failures first.' }
if ($NoInstall) { Finish 'Test only (-NoInstall).' }

# ---- 5. install ---------------------------------------------------------------------------------
Section '5. Install: container "mediamaster" with J:\ as /data'
$missing = @('J:\Movies', 'J:\TV', 'J:\Anime') | Where-Object { -not (Test-Path -LiteralPath $_ -PathType Container) }
Result ($missing.Count -eq 0) ("J:\Movies, J:\TV and J:\Anime exist" + $(if ($missing.Count) { " (missing: $($missing -join ', '))" } else { '' }))
if ($missing.Count) { Finish 'Not installed: a media folder is missing on J:.' }
if ($existing) {
    Result $false "a container named mediamaster already exists ($existing); remove it in Docker Desktop first"
    Finish 'Not installed: a container named mediamaster already exists.'
}
# Time zone for the container (Windows name -> IANA name), written to install\.env.
$tzMap = @{ 'Central Standard Time' = 'America/Chicago'; 'Eastern Standard Time' = 'America/New_York';
            'Mountain Standard Time' = 'America/Denver'; 'US Mountain Standard Time' = 'America/Phoenix';
            'Pacific Standard Time' = 'America/Los_Angeles'; 'Alaskan Standard Time' = 'America/Anchorage';
            'Hawaiian Standard Time' = 'Pacific/Honolulu'; 'Atlantic Standard Time' = 'America/Halifax';
            'GMT Standard Time' = 'Europe/London'; 'W. Europe Standard Time' = 'Europe/Berlin';
            'Romance Standard Time' = 'Europe/Paris'; 'Central Europe Standard Time' = 'Europe/Budapest';
            'AUS Eastern Standard Time' = 'Australia/Sydney'; 'Tokyo Standard Time' = 'Asia/Tokyo';
            'India Standard Time' = 'Asia/Kolkata'; 'UTC' = 'Etc/UTC' }
$winTz = (Get-TimeZone).Id
$tz = $tzMap[$winTz]
if (-not $tz) { $tz = 'Etc/UTC'; Info "time zone '$winTz' not in the short list; the container uses UTC (change TZ in install\.env)" }
$envFile = Join-Path $Here '.env'
$envText = "TZ=$tz`r`n"
if (Test-Path $envFile) {
    $old = Get-Content -LiteralPath $envFile | Where-Object { $_ -notmatch '^TZ=' }
    $envText = ((@($old) + "TZ=$tz") -join "`r`n") + "`r`n"
}
[System.IO.File]::WriteAllText($envFile, $envText, $Utf8)
Info "container time zone $tz (Windows: $winTz)"
$compose = Join-Path $Here 'docker-compose.yml'
$code = Run "docker compose -f `"$compose`" config --quiet"
Result ($code -eq 0) 'install\docker-compose.yml is valid'
if ($code -ne 0) { Finish 'Not installed: the compose file was refused.' }
$code = Run "docker compose -f `"$compose`" up -d"
Result ($code -eq 0) 'container mediamaster started'
if ($code -ne 0) { Finish 'Not installed: docker compose up failed (see above).' }
$state = Wait-Healthy 'mediamaster' 120
Result ($state -eq 'running healthy') "Docker reports mediamaster healthy: $state"
$h = Http-Get 'http://localhost:8642/api/v1/health'
Result ($h.Code -eq 200) "http://localhost:8642 answers (HTTP $($h.Code) $($h.Body))"
$s = Http-Get 'http://localhost:8642/api/v1/setup'
Result (($s.Code -eq 200) -and ($s.Body -match '"needs_setup":\s*true')) 'the first-run wizard is waiting for you (no account yet)'
$seen = Capture 'docker exec mediamaster sh -c "ls -d /data/Movies /data/TV /data/Anime"'
Result (($seen -match '/data/Movies') -and ($seen -match '/data/TV') -and ($seen -match '/data/Anime')) "the container sees /data/Movies, /data/TV and /data/Anime"
# What J: can do inside the container: tools\docker\fs_probe.py makes one temporary folder in
# J:\, tries a hard link and a safe rename on two tiny files of its own, and removes them again.
$probeScript = Join-Path $Root 'tools\docker\fs_probe.py'
$probe = Capture "docker exec -i -u 1000:1000 mediamaster python - /data < `"$probeScript`""
Info $probe
if (($probe -match 'hard links NO') -and ($probe -match 'safe rename not supported')) {
    Result $false 'J: supports neither hard links nor a safe rename, so the app cannot move files there without risking an overwrite'
} elseif ($probe -notmatch 'hard links yes|safe rename yes') {
    Result $false "could not test J: from the container ($probe)"
}
Start-Process 'http://localhost:8642' | Out-Null
Log ''
Log 'Next: in the page that just opened, create your account, then choose the folders' 'Yellow'
Log '      Movies = /data/Movies, TV = /data/TV, Anime = /data/Anime (Browse lists them).' 'Yellow'
Log '      Preview mode is on: the app only shows where files would go until you click Sort.' 'Yellow'
Finish 'Installed: http://localhost:8642'
