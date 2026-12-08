<#
.SYNOPSIS
  LTCMA daily website refresh -- Windows-native, fired by Task Scheduler.

.DESCRIPTION
  Single-source-of-truth pipeline (migration 2026-06-10): the generators run
  natively on Windows Python inside THIS repo clone; no WSL involvement.
  Replaces the old two-clone flow (WSL build + thin host wrapper), which is
  retired -- see AI_PROCEDURES\WEBSITE_REFRESH_WINDOWS_MIGRATION.md.

  Flow:
    0. Take the cross-task repo lock (weekly_model_rebuild.ps1 takes the same
       one) so the two jobs can never touch this clone at the same time.
    1. Verify clean tree (auto-clean generated docs/data leftovers), pull --rebase.
    2. Data refresh (best-effort): 08 signals, 09 priced-in, 10 regimes,
       20 regime tracker, 19 stock analysis, 28 EMBER paper-track,
       35 out-of-sample replay of the public backtests.
    3. Site rebuild: 17 site, 23 strategies, 27 research notes, 25 stock picks,
       21 signals redirect, 18 portfolio, 22 AI copies,
       24 backtests redirect, 31 research library, site rules R1-R9.  (17 and
       23 are load-bearing: failure aborts.)
    4. Mirror docs/ + data/ backup -> Documents\CarlosDuarteWebsite.
    5. Verify as-of stamps + no fxaANEL/fxaOS CSS regression.
    6. git add docs data; commit; push; live-verify GitHub Pages.
  Logs to C:\Users\carlo\Scripts\logs\website_refresh_<date>.log (same place
  as the retired wrapper, so log history stays in one folder).

.PARAMETER BuildOnly
  Build + verify but skip commit/push and the live check (local testing).

.PARAMETER DryRun
  Verify-only: pull, check python + deps + source files. No build, no push.

.NOTES
  Windows-native migration 2026-06-10 (Fable 5). Python deps: see
  requirements.txt (+ yfinance). PYTHONUTF8=1 is forced: the generators print
  Unicode and write UTF-8; default cp1252 console would crash them.
#>
[CmdletBinding()]
param([switch]$BuildOnly, [switch]$DryRun)

$ErrorActionPreference = 'Stop'

# ---- Config -----------------------------------------------------------------
$Repo    = Split-Path -Parent $MyInvocation.MyCommand.Path   # this script lives in the repo root
$Scripts = Join-Path $Repo 'scripts'
$Docs    = Join-Path $Repo 'docs'
$Backup  = 'C:\Users\carlo\Documents\CarlosDuarteWebsite'
$LogDir  = 'C:\Users\carlo\Scripts\logs'
$Today   = Get-Date -Format 'yyyy-MM-dd'
$LogFile = Join-Path $LogDir "website_refresh_$Today.log"
# Live-verify target. The page LIST is no longer hard-coded: it is enumerated from
# docs/ after the build, so a page added by a future generator is covered on day 1.
# The old six-URL literal silently excluded backtests/report/signals/glossary and the
# eight stock_*.html pages -- 18 of 24 pages were never live-checked at all.
$SiteBase = 'https://duiarte.github.io/ltcma'

# generators print Unicode and write UTF-8; force UTF-8 mode on Windows Python
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

# ---- Logging ----------------------------------------------------------------
if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Force $LogDir | Out-Null }
function Log {
    param([string]$Msg, [string]$Level = 'INFO')
    $line = "{0} [{1}] {2}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Level, $Msg
    Write-Host $line
    # Tolerant on purpose: with $ErrorActionPreference='Stop' a full disk makes this
    # throw inside Fail(), which re-enters the catch and dies before REFRESH_ALERT.txt
    # is ever written -- no alert in exactly the case that most needs one.
    Add-Content -Path $LogFile -Value $line -Encoding UTF8 -ErrorAction SilentlyContinue
}

# ---- Cross-task repo lock ---------------------------------------------------
# weekly_model_rebuild.ps1 (Sun 22:00) takes this SAME lock. Both scripts operate
# on this clone and both start by running `git checkout -- docs data` +
# `git clean -fd docs data`, so an overlap lets one wipe the other's in-flight
# output -- and the weekly job could then commit a data/ set that is half its own
# rebuild and half HEAD. The nominal schedules do not overlap, but
# StartWhenAvailable fires a missed Sunday rebuild at next logon, which can land
# minutes before this job's 16:31 slot.
#
# A named MUTEX, not a lock file: Task Scheduler kills a run that hits its
# ExecutionTimeLimit and the OS releases an abandoned mutex (caught below, we take
# ownership); a lock file left by that same kill would deadlock every future run.
# Process exit releases it too, so every Fail() path is safe.
$script:RepoMutex = $null
function Enter-RepoLock {
    param([int]$TimeoutMinutes = 25)
    foreach ($n in @('Global\LTCMA_REPO_LOCK', 'Local\LTCMA_REPO_LOCK')) {
        $m = $null
        try { $m = New-Object System.Threading.Mutex($false, $n) } catch { continue }
        $owned = $false
        try { $owned = $m.WaitOne([TimeSpan]::FromMinutes($TimeoutMinutes)) }
        catch [System.Threading.AbandonedMutexException] { $owned = $true }
        if ($owned) { $script:RepoMutex = $m; Log "Repo lock acquired ($n)."; return $true }
        $m.Dispose()
        return $false   # creatable but contended -- a real timeout, not a namespace problem
    }
    Log "Could not create a repo mutex; proceeding WITHOUT cross-task locking." 'WARN'
    return $true
}
function Exit-RepoLock {
    if ($script:RepoMutex) {
        try { $script:RepoMutex.ReleaseMutex() } catch { }
        $script:RepoMutex.Dispose(); $script:RepoMutex = $null
    }
}

# what the run has published so far: Fail() says it (2026-11-10: the alert said "Nothing was committed or pushed"
# after a run that HAD pushed 6b3384c)
$script:Committed = $null
$script:Pushed = $false
function Fail {
    param([string]$Msg)
    Log $Msg 'ERROR'
    Log ("=== refresh FAILED ({0}s) ===" -f [math]::Round(((Get-Date)-$script:Start).TotalSeconds)) 'ERROR'
    # Tripwire. A Fail() used to be indistinguishable from a clean run unless someone
    # opened the log: the 2026-07-27..08-04 outage ran red for seven weekdays and froze
    # the public site for 12 days before anyone noticed. The digests read this file.
    try {
        Set-Content -Path (Join-Path $LogDir 'REFRESH_ALERT.txt') -Encoding utf8 -Value @"
$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') refresh FAILED
$Msg
Log: $LogFile
$(if ($script:Pushed) { "Commit $($script:Committed) WAS pushed to origin/main; the failure above came after the push (the repo is fine)." }
  elseif ($script:Committed) { "Commit $($script:Committed) was made locally but NOT pushed; origin/main and the public site are still on the last good build." }
  else { 'Nothing was committed or pushed; the public site is still on the last good build.' })
"@
    } catch { }
    # REFRESH_ALERT.txt sat unread in Scripts\logs for the whole 2026-10-09..10-19 outage.
    # Surface it where Carlos looks: Downloads\WEBSITE_ALERT_URGENT.txt + a toast.
    if (-not ($DryRun -or $BuildOnly)) {
        try { & powershell.exe -NoProfile -ExecutionPolicy Bypass -File 'C:\Users\carlo\Scripts\task_failure_monitor.ps1' -Quiet | Out-Null } catch { }
    }
    exit 1
}
function Invoke-Native {
    param([scriptblock]$Script)
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    # Clear first: every caller runs a NATIVE command, so a command that cannot be
    # launched at all (python off PATH mid-run) leaves LASTEXITCODE at the PREVIOUS
    # step's value -- a prior `git status` 0 would report a generator that never ran
    # as a success. $null propagates and `$null -ne 0` is true, so callers fail loudly.
    $global:LASTEXITCODE = $null
    try { $out = & $Script 2>&1 | ForEach-Object { "$_" }; $code = $LASTEXITCODE }
    finally { $ErrorActionPreference = $prev }
    return [pscustomobject]@{ Code = $code; Text = ($out -join "`n") }
}
# Run one generator. Load-bearing steps abort the refresh; the rest warn-and-continue
# (same contract as the retired daily_refresh.sh chain).
function Run-Step {
    param([string]$Name, [switch]$LoadBearing)
    Log "-- $Name"
    $r = Invoke-Native { python (Join-Path $Scripts $Name) }
    if ($r.Code -ne 0) {
        $tail = ($r.Text -split "`n" | Select-Object -Last 12) -join "`n"
        if ($LoadBearing) { Fail "$Name FAILED (load-bearing):`n$tail" }
        Log "$Name failed (continuing):`n$tail" 'WARN'
    } else {
        # 2026-11-10: a step that succeeds can still have left something out (17's home views, 31's library items,
        # 18's marks): its "WARN" lines reach this log instead of being discarded with the rest of its output.
        $warn = @($r.Text -split "`n" | Where-Object { $_ -match '^\s*(\*\*\s*)?WARN\b' })
        if ($warn.Count -gt 0) {
            Log ("$Name OK with {0} warning line(s):`n{1}" -f $warn.Count, (($warn | Select-Object -First 12) -join "`n")) 'WARN'
        }
    }
    return $r
}

# ---- Live verify (step 7), as functions: tools\test_refresh_f7.ps1 runs exactly this code on a throwaway clone ----
# 2026-11-10 (wave r2): a brand-new page (research-library.html) took > 3.5 min to appear on GitHub Pages and the
# 3 x 60 s rounds raised a false F7. Pages that are NEW in this push get extra rounds, checked alone, and only once
# every EXISTING page has passed; an existing page that is still not current after the normal rounds fails as before.
function Get-AddedPages {
    param([string]$From, [string]$To = 'HEAD')
    if (-not $From) { return @() }
    $r = Invoke-Native { git diff --name-only --diff-filter=A $From $To -- 'docs/*.html' }
    if ($r.Code -ne 0) { return @() }
    return @($r.Text -split "`n" | ForEach-Object { $_.Trim() } | Where-Object { $_ -match '^docs/[^/]+\.html$' } |
             ForEach-Object { $_.Substring(5) })
}
function Test-LivePage {
    param([string]$Name, [hashtable]$Stamped)
    $u = "$SiteBase/$Name"
    try {
        # -DisableKeepAlive + one retry (2026-09-30): after the 60s sleep the first
        # requests reused a pooled keep-alive socket the server had already closed
        # and hung to the 30s timeout -- always the FIRST pages alphabetically
        # (backtests.html, bt_buy_the_dip.html), which curl served in 0.2s. That
        # false F7 failed the 09-30 run after a successful publish.
        try { $resp = Invoke-WebRequest -Uri $u -UseBasicParsing -TimeoutSec 30 -DisableKeepAlive }
        catch { Start-Sleep -Seconds 3
                $resp = Invoke-WebRequest -Uri $u -UseBasicParsing -TimeoutSec 30 -DisableKeepAlive }
        if ($resp.StatusCode -ne 200) { return ("{0} HTTP {1}" -f $Name, $resp.StatusCode) }
        if ($Stamped.ContainsKey($Name)) {
            $ok = ($resp.Content -match ("As of {0}" -f [regex]::Escape($Today))) -or `
                  ($resp.Content -match ("As of {0}" -f [regex]::Escape($TodayLong)))
            if (-not $ok -and $MorningRun) {
                $ok = ($resp.Content -match ("As of {0}" -f [regex]::Escape($Yesterday))) -or `
                      ($resp.Content -match ("As of {0}" -f [regex]::Escape($YesterdayLong)))
            }
            if (-not $ok) { return ("{0} serving a stale 'As of'" -f $Name) }
        }
    } catch {
        return ("{0} unreachable: {1}" -f $Name, $_.Exception.Message)
    }
    return $null
}
function Invoke-LiveVerify {
    param([string[]]$Pages, [hashtable]$Stamped, [string[]]$NewPages = @(), [int]$Rounds = 3,
          [int]$ExtraRounds = 5, [int]$SleepSeconds = 60)
    $bad = @(); $badNames = @()
    for ($round = 1; $round -le $Rounds; $round++) {
        Log ("Waiting {0}s for GitHub Pages (round {1}/{2})..." -f $SleepSeconds, $round, $Rounds)
        Start-Sleep -Seconds $SleepSeconds
        $bad = @(); $badNames = @()
        foreach ($n in $Pages) {
            $b = Test-LivePage -Name $n -Stamped $Stamped
            if ($b) { $bad += $b; $badNames += $n }
        }
        if ($bad.Count -eq 0) {
            Log ("LIVE OK: all {0} pages HTTP 200; every stamped page shows today (round {1})." -f $Pages.Count, $round)
            return [pscustomobject]@{ Ok = $true; Bad = @(); Message = '' }
        }
        Log ("LIVE round {0}: {1} page(s) not current yet -- {2}" -f $round, $bad.Count, (($bad | Select-Object -First 6) -join '; ')) 'WARN'
    }
    $oldBad = @($badNames | Where-Object { $NewPages -notcontains $_ })
    if ($oldBad.Count -eq 0 -and $badNames.Count -gt 0 -and $ExtraRounds -gt 0) {
        # only pages that are NEW in this push are missing: GitHub Pages can take longer to serve a new path
        $left = @($badNames)
        Log ("Only page(s) new in this push are not served yet ({0}): up to {1} extra round(s) for them alone." -f ($left -join ', '), $ExtraRounds) 'WARN'
        for ($x = 1; $x -le $ExtraRounds; $x++) {
            Log ("Waiting {0}s for GitHub Pages (new pages, extra round {1}/{2})..." -f $SleepSeconds, $x, $ExtraRounds)
            Start-Sleep -Seconds $SleepSeconds
            $bad = @(); $still = @()
            foreach ($n in $left) {
                $b = Test-LivePage -Name $n -Stamped $Stamped
                if ($b) { $bad += $b; $still += $n }
            }
            if ($still.Count -eq 0) {
                Log ("LIVE OK: all {0} pages HTTP 200; the new page(s) {1} appeared in extra round {2}." -f $Pages.Count, ($left -join ', '), $x)
                return [pscustomobject]@{ Ok = $true; Bad = @(); Message = '' }
            }
            $left = $still
        }
        return [pscustomobject]@{ Ok = $false; Bad = $bad; Message = ("Pushed $hash; every existing page is live, but the page(s) new in this push are still not served after $Rounds + $ExtraRounds rounds ({0} page(s)). This is failure mode F7 for a NEW path -- check the 'pages build and deployment' workflow:`n{1}" -f $bad.Count, (($bad | Select-Object -First 12) -join "`n")) }
    }
    return [pscustomobject]@{ Ok = $false; Bad = $bad; Message = ("Pushed $hash but GitHub Pages is still not serving it after $Rounds rounds ({0} page(s)). This is failure mode F7 -- check the 'pages build and deployment' workflow, NOT refresh.yml:`n{1}" -f $bad.Count, (($bad | Select-Object -First 12) -join "`n")) }
}

$script:Start = Get-Date
$mode = if ($DryRun) {'DRY RUN'} elseif ($BuildOnly) {'BUILD ONLY'} else {'LIVE'}
Log "=== Windows-native refresh START ($mode) ==="

. (Join-Path $PSScriptRoot 'repo_hygiene.ps1')   # Invoke-AbandonedWipStash
try {
    Set-Location $Repo

    # ---- 0. cross-task repo lock -------------------------------------------
    if (-not (Enter-RepoLock -TimeoutMinutes 25)) {
        Fail "Another LTCMA job holds the repo lock and did not release it within 25 min (weekly_model_rebuild.ps1 running long, or a wedged run). Refusing to build -- a concurrent 'git checkout -- docs data' would destroy its in-flight model rebuild."
    }

    # ---- 1. clean tree + pull ----------------------------------------------
    $r = Invoke-Native { git status --porcelain }
    if ($r.Code -ne 0) { Fail "git status failed: $($r.Text)" }
    if ($r.Text.Trim()) {
        # Classify on the RAW porcelain line: `XY PATH`, XY exactly two status chars.
        # Trimming first strips the status column, so the old alternation only ever
        # covered M/MM/?? -- a deleted or added generated page (' D docs/x', 'A  docs/x',
        # 'UU ...', 'R  a -> b') fell through to "non-generated" and hard-aborted the run.
        $dirty = $r.Text -split "`n" | Where-Object { $_.Trim() }
        $nonGenerated = $dirty | Where-Object { $_ -notmatch '^.{2}\s+"?(docs/|data/)' }
        # Abandoned WIP (idle >= 12 h) is stashed + patched, not fought over and not
        # allowed to freeze the site: 2026-10-09..10-19 it blocked 6 refreshes (repo_hygiene.ps1).
        if ($nonGenerated -and -not (Invoke-AbandonedWipStash -Porcelain $nonGenerated -Job 'daily_refresh')) {
            Fail "Working tree DIRTY beyond generated artifacts:`n$($r.Text)"
        }
        (Invoke-Native { git checkout -- docs data }) | Out-Null
        (Invoke-Native { git clean -fd docs data }) | Out-Null
        Log ("Auto-cleaned {0} generated leftovers from a prior interrupted run." -f $dirty.Count) 'WARN'
    }
    # Conflict-safe pull. Generated docs/ + data/ legitimately diverge between the
    # local build and origin on every push, so a plain `git pull --rebase` can STOP
    # on a generated-file conflict and leave the clone half-rebased -- which wedged
    # the daily task for 4 days (the 2026-06-18..23 rebase-trap). `-X theirs` auto-
    # resolves conflicting hunks (every file is regenerated below, so which side wins
    # a generated hunk is irrelevant) so the rebase always COMPLETES instead of hanging.
    $r = Invoke-Native { git pull --rebase -X theirs origin main }
    if ($r.Code -ne 0) {
        # Still failed: clean up the half-done rebase and recover ONLY if the local-
        # vs-origin divergence is generated artifacts (docs/ + data/). If any local
        # commit touched SOURCE (scripts/, *.ps1, *.md, etc.), refuse to auto-reset --
        # that path is how unpushed feature work (e.g. EMBER) could be destroyed -- and
        # stop loudly for a human.
        (Invoke-Native { git rebase --abort }) | Out-Null
        $localFiles = (Invoke-Native { git diff --name-only origin/main...HEAD }).Text.Trim()
        $srcFiles = $localFiles -split "`n" | ForEach-Object { $_.Trim() } |
                    Where-Object { $_ -and ($_ -notmatch '^(docs/|data/)') }
        if ($srcFiles) {
            Fail ("git pull --rebase failed and local commits touch SOURCE files; refusing to auto-reset (manual reconciliation needed):`n{0}" -f ($srcFiles -join "`n"))
        }
        (Invoke-Native { git reset --hard origin/main }) | Out-Null
        Log "pull --rebase conflicted on generated artifacts only; reset to origin/main (local generated commits rebuilt below)." 'WARN'
    }
    Log "Tree clean; pulled origin/main."

    # ---- DryRun: environment checks only ------------------------------------
    $r = Invoke-Native { python -c "import pandas,numpy,plotly,yfinance,openpyxl,markdown,requests;print('ENV OK')" }
    if ($r.Code -ne 0) { Fail "Python env check failed (deps missing?):`n$($r.Text)" }
    # guard: paths.ROOT must be THIS repo, never the stale C:\Users\carlo\LTCMA decoy
    Push-Location $Scripts
    $rootChk = (Invoke-Native { python -c "import paths;print(paths.ROOT)" }).Text.Trim()
    Pop-Location
    if ($rootChk -ne $Repo) { Fail "paths.ROOT resolves to '$rootChk', expected '$Repo'" }
    Log "Python env OK; paths.ROOT = $rootChk"
    # Yahoo transport self-test (2026-10-23; offline, nothing is sent). Exit 1 = a policy failure:
    # a script in the repo would reach Yahoo outside scripts\yahoo_session.py (a browser-
    # impersonating client), or the honest layers did not install -- abort before any fetch.
    # Exit 2 = untested yfinance/curl_cffi versions, or CURL_IMPERSONATE was set (removed in every
    # process that imports the helper) -- warn and continue.
    Push-Location $Scripts
    $yst = Invoke-Native { python yahoo_session.py --selftest }
    Pop-Location
    if ($yst.Code -eq 2) {
        Log ("Yahoo transport self-test WARN (continuing):`n{0}" -f $yst.Text) 'WARN'
    } elseif ($yst.Code -ne 0) {
        Fail ("Yahoo transport self-test FAILED (fetch policy: no browser impersonation):`n{0}" -f $yst.Text)
    } else {
        Log "Yahoo transport self-test OK."
    }
    if ($DryRun) {
        Log "=== DRY RUN OK ($([math]::Round(((Get-Date)-$script:Start).TotalSeconds))s) ==="
        exit 0
    }

    # ---- 2. data refresh (best-effort) ---------------------------------------
    Push-Location $Scripts
    Run-Step '08_fetch_signals.py'   | Out-Null
    Run-Step '09_priced_in.py'       | Out-Null
    Run-Step '10_regimes.py'         | Out-Null
    Run-Step '20_regime_tracker.py'  | Out-Null
    Run-Step '19_stock_analysis.py'  | Out-Null
    Run-Step '28_ember_ensemble.py'  | Out-Null   # accumulates EMBER paper-track NAV (best-effort)
    # Out-of-sample replay of the public backtests (2026-10-07): re-runs the FROZEN private engines
    # on fresh public prices -> data/bt_replay/<key>.json, which 23 (card line) and 24 (bt_*.html
    # chart) render, so it must run before both. Host-only + best-effort: without the private code
    # or the network it SKIPs (exit 0) and the committed replay stays; a broken seam exits 1 = WARN.
    Run-Step '35_bt_replay.py'       | Out-Null

    # Peak-base sidecar: roll the last VALIDATED walk forward to today's prices + FX
    # (2026-09-30). Before this, nothing scheduled touched it and the Performance block
    # + home card froze at the manual chain's date for a week behind an "As of today"
    # header. Best-effort on purpose: if it refuses (new broker fills need a re-walk) or
    # pricing fails, the pages keep their honest older date and the freshness guard in
    # step 8 turns that into an alert instead of blocking every other page.
    Run-Step '29_peak_rollforward.py' | Out-Null

    # ---- 3. site rebuild ------------------------------------------------------
    Run-Step '17_build_site.py'      -LoadBearing | Out-Null
    Run-Step '23_strategies.py'      -LoadBearing | Out-Null
    Run-Step '27_research_notes.py'  | Out-Null
    # Market Intel consensus page (2026-10-07): RENDER ONLY from data/market_intel/consensus_public.json,
    # which the monthly task market-intel-monthly produces off-repo. Best-effort: a render failure
    # must not block the other pages. MARKET_INTEL_SPEC.md / WEBSITE_PIPELINES_GAPS.md.
    Run-Step '30_market_intel.py'    | Out-Null
    Run-Step '25_stock_picks.py'     | Out-Null
    Run-Step '21_stock_signals.py'   | Out-Null
    # LoadBearing: portfolio.html has a HARD as-of gate below, so a best-effort 18 is a
    # lie the script tells itself -- it "continues", then dies 4s later on a downstream
    # symptom that names the wrong cause. Any page with an as-of gate needs its
    # generator load-bearing, so the log names the real failure on day 1.
    Run-Step '18_portfolio.py'       -LoadBearing | Out-Null
    # 26_real_numbers_refresh.py retired 2026-12-08: the private pages it wrote showed an old
    # book. The private view is built from the walk, outside this repo.
    Run-Step '22_ai_copies.py'       | Out-Null
    Run-Step '24_backtests.py'       | Out-Null
    # Research Library (2026-11-10, the header's Research corner): indexes every research item the steps above
    # just published (17 report sections, 27 notes, 23/24 strategies + backtest reports, 17 projects, 19 stock
    # pages) and lists the sources behind the public pages, checking every link against those pages -- so it runs
    # after all of them and before 34. Best-effort: an item whose link no longer resolves is left out, never
    # published broken; the page is still written and the step exits 2, so the log shows "failed (continuing)" + why.
    Run-Step '31_research_library.py' | Out-Null
    # Site rules R1-R9 (tools/ds_gate.py --rules-only): the header on every page, every page reachable, Street held,
    # image credits / budgets / metadata, the home summary against the pages it restates (a pair built from two
    # data vintages is a WARN), the library's links and sources, no figure shown twice on a page (R8, 2026-11-10),
    # dark mode: every page themed, no light-only colour, the chart palette map sound (R9, 2026-11-10 wave r2).
    # Best-effort: it writes nothing and never blocks.
    Run-Step 'guard_site_rules.py'   | Out-Null
    # Content-age audit (2026-10-07): runs pipeline v2 layer 7 against what was JUST built and
    # emits docs/internal/freshness.html (unlinked). Must follow every generator. Best-effort:
    # host-only inputs; on failure the committed page stays and shows its own stamp. Layer 7
    # raises Scripts\logs\WEBSITE_ALERT.txt (+ a toast on a regime change); the watchdog reads it.
    Run-Step '34_site_freshness.py'  | Out-Null
    # techo de 2 decimales en todo lo visible (Carlos, 2026-09-24). Corre AL FINAL:
    # tiene que ver el HTML ya publicado por todos los generadores de arriba.
    Run-Step 'guard_decimals.py'     -LoadBearing | Out-Null
    # Snapshot block retired 2026-10-06 (Carlos). Stale clones/jobs have resurrected
    # deleted content before; this fails the refresh BEFORE commit if it reappears.
    # Every writer of docs/ is listed in AI_PROCEDURES\WEBSITE_PUSH_SOURCES.md.
    Run-Step 'guard_no_snapshot.py'  -LoadBearing | Out-Null
    # Wave r3s: public pages describe the retail broker and its trading platform in general words (Carlos,
    # 2026-11-17). The generators write neutral words (scripts/vendor_names.py); this fails the refresh BEFORE
    # the commit if a retail-broker / trading-platform name still slips into a public file (docs/ + data/, every
    # file type), so it never reaches GitHub. Load-bearing like the two guards above. The scrub and this guard
    # read the PRIVATE term list (Documents\LTCMA_private\vendor_terms.txt, outside the repo). Without it the
    # refresh already stops at 17_build_site.py (TermsMissing: the private term list ... is missing), and this
    # step would fail too (fail closed): put the file back, check it with `python scripts\vendor_names.py
    # --terms`, re-run.
    Run-Step 'guard_vendor_names.py' -LoadBearing | Out-Null
    Pop-Location
    Log "Site rebuild complete."
    # Yahoo fetch-policy gaps (2026-10-23): scripts\yahoo_session.py never retries a 401/403/410/
    # 429, stops Yahoo for the rest of that script, and appends each block (and each page kept at
    # its committed copy by 19/25) to YAHOO_ALERT.txt. Best-effort steps discard their stderr on
    # success, so today's lines are surfaced here.
    $yAlert = Join-Path $LogDir 'YAHOO_ALERT.txt'
    if (Test-Path $yAlert) {
        $yToday = @(Select-String -Path $yAlert -Pattern ('^' + [regex]::Escape($Today)))
        if ($yToday.Count -gt 0) {
            Log ("Yahoo refused/blocked requests today ({0} line(s)) -- recorded gaps, nothing retried:" -f $yToday.Count) 'WARN'
            $yToday | Select-Object -Last 10 | ForEach-Object { Log "  $($_.Line)" 'WARN' }
        }
    }

    # ---- 4. mirror backup -----------------------------------------------------
    if (-not (Test-Path $Backup)) { New-Item -ItemType Directory -Force $Backup | Out-Null }
    Copy-Item -Path (Join-Path $Repo 'docs') -Destination $Backup -Recurse -Force
    Copy-Item -Path (Join-Path $Repo 'data') -Destination $Backup -Recurse -Force
    Log "Mirrored docs/ + data/ -> $Backup"

    # ---- 5. verify as-of stamps + CSS regression ------------------------------
    $Yesterday     = (Get-Date).AddDays(-1).ToString('yyyy-MM-dd')
    $YesterdayLong = (Get-Date).AddDays(-1).ToString('dd MMM yyyy')
    $TodayLong     = Get-Date -Format 'dd MMM yyyy'
    $MorningRun    = (Get-Date).Hour -lt 12
    $portfolio = Join-Path $Docs 'portfolio.html'
    $asof = Select-String -Path $portfolio -Pattern ("As of {0}" -f $Today) -SimpleMatch
    if (-not $asof -and $MorningRun) {
        $asof = Select-String -Path $portfolio -Pattern ("As of {0}" -f $Yesterday) -SimpleMatch
        if ($asof) { Log "portfolio.html as-of is $Yesterday (pre-noon run; latest US close) - accepted." }
    }
    if (-not $asof) {
        $haveAny = Select-String -Path $portfolio -Pattern 'As of' -SimpleMatch | Select-Object -First 1
        Fail ("portfolio.html as-of mismatch (today {0}). Found: {1}" -f $Today, ($haveAny.Line))
    }
    $regimeFile = Join-Path $Docs 'regime.html'
    $regAsof = Select-String -Path $regimeFile -Pattern ("As of {0}" -f $TodayLong) -SimpleMatch
    if (-not $regAsof -and $MorningRun) {
        $regAsof = Select-String -Path $regimeFile -Pattern ("As of {0}" -f $YesterdayLong) -SimpleMatch
    }
    if (-not $regAsof) {
        $haveReg = Select-String -Path $regimeFile -Pattern 'class="asof"' | Select-Object -First 1
        Fail ("regime.html as-of mismatch (today {0}). Found: {1}" -f $TodayLong, ($haveReg.Line))
    }
    # F3 guard, exact (2026-11-24): the mangled tokens are exact-case and follow ':' (background:@PANEL, color:@POS
    # in scripts/fxa_section.py). Select-String is case-insensitive by default, and Plotly's base64 arrays
    # ("bdata", '/' JSON-escaped as \u002f) matched 'fxaOS' in regime.html on 2026-11-24 16:31 (false positive).
    $regression = Select-String -Path (Join-Path $Docs '*.html') -CaseSensitive -Pattern '(?<![A-Za-z0-9+/])fxa(?:ANEL|OS)'
    if (($regression | Measure-Object).Count -gt 0) {
        $where = ($regression | Select-Object -ExpandProperty Filename -Unique) -join ', '
        Fail ("CSS regression: fxaANEL/fxaOS found in {0}. Aborting." -f $where)
    }
    Log "As-of + regression checks passed."

    if ($BuildOnly) {
        Log "=== BUILD ONLY OK ($([math]::Round(((Get-Date)-$script:Start).TotalSeconds))s) -- not committing ==="
        exit 0
    }

    # ---- 6. commit + push + live verify ---------------------------------------
    $preHead = (Invoke-Native { git rev-parse HEAD }).Text.Trim()   # step 7: which pages are NEW in this push
    (Invoke-Native { git add docs data }) | Out-Null
    $staged = (Invoke-Native { git diff --cached --name-only }).Text.Trim()
    if (-not $staged) {
        # Still resolve $hash: the live-verify below reports it, and an unset
        # variable there would blame an empty commit for a Pages failure.
        $hash = (Invoke-Native { git rev-parse --short HEAD }).Text.Trim()
        Log "No changes to commit (pages already current)." 'WARN'
    } else {
        $msg = "chore: daily website refresh $Today (Windows-native Task Scheduler)"
        $r = Invoke-Native { git commit -m $msg }
        if ($r.Code -ne 0) { Fail "git commit failed: $($r.Text)" }
        $hash = (Invoke-Native { git rev-parse --short HEAD }).Text.Trim()
        $script:Committed = $hash
        $r = Invoke-Native { git push origin main }
        if ($r.Code -ne 0) { Fail "git push failed:`n$($r.Text)" }
        $script:Pushed = $true
        Log "Pushed $hash to origin/main."
        Log "COMMIT_HASH=$hash"
    }

    # ---- 7. live verify -- ENFORCING, with retries for Pages deploy lag -------
    # Every page under docs/ is checked for HTTP 200; the pages that carry an
    # "As of" stamp in the freshly-built file must serve that same date live.
    # The stamp-bearing set is derived from the build, never hard-coded, so it
    # tracks generator changes (index.html gained/lost its stamp twice already).
    #
    # This used to log a WARN and still report DONE, which meant an F7 Pages
    # deploy failure -- push green, site frozen -- was indistinguishable from a
    # healthy run in the log. It now fails the run, which writes REFRESH_ALERT.txt.
    $pageFiles = Get-ChildItem (Join-Path $Docs '*.html') |
                 Where-Object { $_.Name -notlike '_scratch*' } | Sort-Object Name
    $stamped = @{}
    foreach ($f in $pageFiles) {
        $hit = Select-String -Path $f.FullName -Pattern ("As of {0}" -f $Today), ("As of {0}" -f $TodayLong) -SimpleMatch |
               Select-Object -First 1
        if ($hit) { $stamped[$f.Name] = $true }
    }
    Log ("Live-verifying {0} pages ({1} of them carry a today-stamped 'As of')." -f $pageFiles.Count, $stamped.Count)

    $newPages = @(Get-AddedPages -From $preHead -To 'HEAD')
    if ($newPages.Count -gt 0) { Log ("New in this push: {0}" -f ($newPages -join ', ')) }
    $lv = Invoke-LiveVerify -Pages @($pageFiles | ForEach-Object { $_.Name }) -Stamped $stamped -NewPages $newPages
    if (-not $lv.Ok) { Fail $lv.Message }

    # ---- 8. freshness of EVERY stamp on EVERY live page -----------------------
    # Step 7 only re-checks pages that were already stamped today in the build, so a
    # page (or a block inside one) carrying an OLD date was excluded by construction
    # and could never fail -- how "Performance as of 2026-09-23" survived a week of
    # green runs. This reads every stamp off the live bytes. Runs AFTER publishing on
    # purpose: one stale block must not hold back the other 22 pages, but it must not
    # pass silently either -- alert file + non-zero exit.
    $fg = Invoke-Native { python (Join-Path $Scripts 'guard_freshness.py') }
    ($fg.Text -split "`n") | ForEach-Object { Log "  $_" }
    if ($fg.Code -ne 0) {
        Log "FRESHNESS GUARD FAILED: published $hash, but stale date stamps are live (above)." 'ERROR'
        try {
            Set-Content -Path (Join-Path $LogDir 'REFRESH_ALERT.txt') -Encoding utf8 -Value @"
$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') refresh PUBLISHED WITH STALE STAMPS
$($fg.Text)
Log: $LogFile
The site was updated ($hash); the pages/blocks listed as STALE were not.
"@
        } catch { }
        Log ("=== refresh DONE WITH STALE STAMPS ({0}s) ===" -f [math]::Round(((Get-Date)-$script:Start).TotalSeconds)) 'ERROR'
        Exit-RepoLock
        exit 2
    }

    Remove-Item (Join-Path $LogDir 'REFRESH_ALERT.txt') -ErrorAction SilentlyContinue
    Log "=== refresh DONE ($([math]::Round(((Get-Date)-$script:Start).TotalSeconds))s) ==="
    Exit-RepoLock
    exit 0
}
catch {
    Fail ("Unhandled: {0}`n{1}" -f $_.Exception.Message, $_.ScriptStackTrace)
}
finally { Exit-RepoLock }
