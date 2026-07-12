<#
.SYNOPSIS
    Registra (o desinstala) el Scheduled Task "RTBFlow-SupervisorWatchdog" que
    relanza el supervisor de RTB-Flow tras una suspensión/caída del host
    (fix H1 — 15h audit: cuando Windows suspende, TODO el stack muere de golpe
    y nada lo relanza automáticamente).

.DESCRIPTION
    Decisión final (ver CLAUDE.md / auditoría H1): Windows Scheduled Task, NO
    un Windows Service. Un Service necesitaría pywin32 + un wrapper de service
    control y NO tiene un trigger nativo de "el sistema acaba de despertar de
    Modern Standby" — un Scheduled Task sí, vía el evento Kernel-Power 107/507.
    El watchdog en sí (scripts/supervisor_watchdog.py) es stateless: una sola
    pasada de decisión, sin proceso residente.

    Triggers registrados:
      1. AtLogon del usuario que instala, con 1 minuto de retraso (deja que el
         resto del arranque de la sesión se asiente antes de competir por
         CPU/disco). A2-007: NO es un BootTrigger — con LogonType=
         InteractiveToken un trigger de boot no puede lanzar (no hay sesión
         interactiva en el boot todavía) y quedaba muerto/erroneando; el logon
         del operador ES el momento más temprano en que este task puede correr.
      2. Evento del Event Log System, source "Microsoft-Windows-Kernel-Power",
         IDs 107 (resume de sleep clásico) Y 507 (resume de Modern
         Standby/Connected Standby) — con ~30s de retraso.
      3. Repetición cada 3 minutos, indefinidamente (respaldo — cubre el caso
         de que ni el evento ni el AtLogon dispararan, p.ej. un crash sin
         suspensión de por medio).

    Los triggers de evento no se pueden expresar con New-ScheduledTaskTrigger
    (no soporta EventTrigger con subscription XML) — por eso el task se
    registra desde un bloque XML completo vía -Xml.

    Cuenta (C3): el task corre como el USUARIO que instala (InteractiveToken),
    NO como SYSTEM — así el supervisor spawneado usa el python, el entorno y
    la propiedad de procesos del operador (idéntico a un `supervisor.py start`
    manual). Consecuencia: solo corre mientras ese usuario tiene sesión
    iniciada. Ver docs/DEPTH_AND_SUPERVISOR.md para la alternativa S4U
    ("run whether logged on or not") y sus caveats.

.PARAMETER Python
    Ruta al python.exe a usar para correr el watchdog. Por defecto, el que
    resuelva `Get-Command python` al momento de instalar (se BAKEA en el XML
    del task — un venv distinto luego no lo mueve, hay que reinstalar).

.PARAMETER Uninstall
    Desregistra el Scheduled Task. NO detiene el supervisor en sí — el
    watchdog y el supervisor son procesos independientes.

.EXAMPLE
    # Como administrador:
    .\scripts\install_watchdog.ps1

.EXAMPLE
    .\scripts\install_watchdog.ps1 -Python "C:\Python311\python.exe"

.EXAMPLE
    .\scripts\install_watchdog.ps1 -Uninstall
#>
[CmdletBinding()]
param(
    [string]$Python = $(try { (Get-Command python -ErrorAction Stop).Source } catch { $null }),
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"

$TaskName = "RTBFlow-SupervisorWatchdog"
$RootDir = Split-Path -Parent $PSScriptRoot
$WatchdogScript = Join-Path $RootDir "scripts\supervisor_watchdog.py"

# ── Chequeo de elevación (registrar triggers AtStartup/de evento requiere admin) ──
$IsAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $IsAdmin) {
    Write-Host "ERROR: este script necesita una consola de PowerShell ELEVADA (Ejecutar como administrador)." -ForegroundColor Red
    Write-Host "Registrar triggers AtStartup y de evento del sistema (Kernel-Power) requiere privilegios de administrador." -ForegroundColor Red
    exit 1
}

if ($Uninstall) {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($existing) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "Scheduled Task '$TaskName' desregistrado." -ForegroundColor Green
    } else {
        Write-Host "Scheduled Task '$TaskName' no estaba instalado (nada que hacer)." -ForegroundColor Yellow
    }
    Write-Host "NOTA: esto NO detiene el supervisor si sigue corriendo — es un proceso" -ForegroundColor Yellow
    Write-Host "independiente. Usá 'python scripts/supervisor.py stop' para eso." -ForegroundColor Yellow
    Write-Host "NOTA 2: para mantener el stack ABAJO no hace falta desinstalar el task:" -ForegroundColor Yellow
    Write-Host "un 'supervisor.py stop' deja un marker de stop intencional que el" -ForegroundColor Yellow
    Write-Host "watchdog respeta (no relanza) hasta el próximo 'start'." -ForegroundColor Yellow
    exit 0
}

if (-not $Python -or -not (Test-Path $Python)) {
    Write-Host "ERROR: no se pudo resolver un python.exe válido." -ForegroundColor Red
    Write-Host "Pasá la ruta explícita: .\scripts\install_watchdog.ps1 -Python 'C:\ruta\python.exe'" -ForegroundColor Red
    exit 1
}

# ── C3: validar que el python bakeado REALMENTE corre ──
# `Get-Command python` en una consola admin suele resolver el alias de
# WindowsApps, que puede ser un stub roto o inaccesible para el contexto del
# task. Un intérprete roto se caza ACÁ en la instalación, no en silencio a
# las 3 AM cuando el guardián nunca guarda.
try {
    $pyVersion = & $Python --version 2>&1
    if ($LASTEXITCODE -ne 0) { throw "exit code $LASTEXITCODE" }
} catch {
    Write-Host "ERROR: el python bakeado no ejecuta ($Python): $_" -ForegroundColor Red
    Write-Host "Probablemente es el alias de WindowsApps u otro stub roto." -ForegroundColor Red
    Write-Host "Pasá un intérprete real: .\scripts\install_watchdog.ps1 -Python 'C:\ruta\python.exe'" -ForegroundColor Red
    exit 1
}
Write-Host "Python validado: $pyVersion ($Python)" -ForegroundColor Gray

if (-not (Test-Path $WatchdogScript)) {
    Write-Host "ERROR: no se encontró $WatchdogScript" -ForegroundColor Red
    exit 1
}

# ── C3: el task corre como el USUARIO interactivo, NO como SYSTEM ──
# Bajo SYSTEM (S-1-5-18): (a) el python per-user de WindowsApps es inaccesible
# → el guardián muere antes de loguear; (b) el supervisor spawneado pierde
# los overrides env-de-proceso del operador (DEPTH_L2_RAW_*, BACKEND_*_WAIT_S);
# (c) un `stop` sin elevar no puede matar un supervisor propiedad de SYSTEM.
# Con InteractiveToken el stack corre exactamente como un `supervisor.py start`
# manual del operador. Trade-off documentado: el task solo corre mientras ese
# usuario tiene sesión iniciada (ver docs/DEPTH_AND_SUPERVISOR.md — alternativa
# S4U/"run whether logged on or not" y sus caveats).
$TaskUser = "$env:USERDOMAIN\$env:USERNAME"

# ── W6: escapar TODO lo interpolado en el XML ──
# Un path con & < > " ' rompería Register-ScheduledTask -Xml DESPUÉS de haber
# desregistrado el task viejo → máquina sin watchdog. Escapar siempre.
$PythonXml = [System.Security.SecurityElement]::Escape($Python)
$WatchdogScriptXml = [System.Security.SecurityElement]::Escape($WatchdogScript)
$RootDirXml = [System.Security.SecurityElement]::Escape($RootDir)
$TaskUserXml = [System.Security.SecurityElement]::Escape($TaskUser)

# ── XML del task (los triggers de evento no se pueden armar con New-ScheduledTaskTrigger) ──
# EventTrigger sobre el canal System, filtrado por Provider Kernel-Power e
# Id 107 (resume clásico) o 507 (resume de Modern/Connected Standby).
$TaskXml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Relanza el supervisor de RTB-Flow tras una suspension/caida del host (fix H1). Watchdog stateless: una sola pasada de decision por invocacion.</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <Delay>PT1M</Delay>
      <UserId>$TaskUserXml</UserId>
    </LogonTrigger>
    <EventTrigger>
      <Enabled>true</Enabled>
      <Delay>PT30S</Delay>
      <Subscription>&lt;QueryList&gt;&lt;Query Id="0" Path="System"&gt;&lt;Select Path="System"&gt;*[System[Provider[@Name='Microsoft-Windows-Kernel-Power'] and (EventID=107 or EventID=507)]]&lt;/Select&gt;&lt;/Query&gt;&lt;/QueryList&gt;</Subscription>
    </EventTrigger>
    <TimeTrigger>
      <Enabled>true</Enabled>
      <StartBoundary>2026-01-01T00:00:00</StartBoundary>
      <Repetition>
        <Interval>PT3M</Interval>
        <Duration>P10000D</Duration>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
    </TimeTrigger>
  </Triggers>
  <Principal id="Author">
    <UserId>$TaskUserXml</UserId>
    <LogonType>InteractiveToken</LogonType>
    <RunLevel>LeastPrivilege</RunLevel>
  </Principal>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT5M</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>$PythonXml</Command>
      <Arguments>&quot;$WatchdogScriptXml&quot;</Arguments>
      <WorkingDirectory>$RootDirXml</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"@

# ── Idempotencia: si ya existe, se re-registra desde cero ──
$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "Scheduled Task '$TaskName' ya existe — re-registrando..." -ForegroundColor Yellow
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}

Register-ScheduledTask -TaskName $TaskName -Xml $TaskXml | Out-Null

Write-Host "Scheduled Task '$TaskName' instalado." -ForegroundColor Green
Write-Host "  Python:    $Python" -ForegroundColor Gray
Write-Host "  Script:    $WatchdogScript" -ForegroundColor Gray
Write-Host "  Cuenta:    $TaskUser (InteractiveToken — solo corre con sesión iniciada)" -ForegroundColor Gray
Write-Host "  Triggers:  AtLogon de $TaskUser (+1min) | Kernel-Power 107/507 resume (+30s) | cada 3min" -ForegroundColor Gray
Write-Host ""
Write-Host "Probá una pasada en seco antes de confiar en la instalación:" -ForegroundColor Cyan
Write-Host "  python scripts\supervisor_watchdog.py --dry-run" -ForegroundColor Cyan
Write-Host "Log del watchdog: logs\watchdog.log" -ForegroundColor Cyan
Write-Host ""
Write-Host "Para desinstalar: .\scripts\install_watchdog.ps1 -Uninstall" -ForegroundColor Gray
