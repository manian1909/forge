# Wi-Fi / Bluetooth radio and the mobile hotspot through WinRT (no admin rights).
#   radios.ps1 -What wifi|bluetooth|hotspot -State on|off|status
param([Parameter(Mandatory)][string]$What, [Parameter(Mandatory)][string]$State)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, [type]$t) { $task = $asTask.MakeGenericMethod($t).Invoke($null, @($op)); $task.Wait(-1) | Out-Null; $task.Result }

if ($What -eq 'hotspot') {
    $null = [Windows.Networking.Connectivity.NetworkInformation, Windows.Networking.Connectivity, ContentType = WindowsRuntime]
    $null = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager, Windows.Networking.NetworkOperators, ContentType = WindowsRuntime]
    $profile = [Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile()
    if (-not $profile) { 'Error: no internet connection to share'; exit }
    $m = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringManager]::CreateFromConnectionProfile($profile)
    $rt = [Windows.Networking.NetworkOperators.NetworkOperatorTetheringOperationResult]
    if ($State -eq 'status') { "hotspot is $($m.TetheringOperationalState)"; exit }
    $r = if ($State -eq 'on') { Await ($m.StartTetheringAsync()) $rt } else { Await ($m.StopTetheringAsync()) $rt }
    if ($r.Status -eq 'Success') {
        $cfg = $m.GetCurrentAccessPointConfiguration()
        if ($State -eq 'on') { "hotspot on: $($cfg.Ssid) (password $($cfg.Passphrase))" } else { 'hotspot off' }
    } else { "Error: hotspot $($r.Status) $($r.AdditionalErrorMessage)" }
    exit
}

$null = [Windows.Devices.Radios.Radio, Windows.System.Devices, ContentType = WindowsRuntime]
$access = [Windows.Devices.Radios.RadioAccessStatus]
$null = Await ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) $access
$radios = Await ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$kind = @{ wifi = 'WiFi'; bluetooth = 'Bluetooth' }[$What]
$radio = $radios | Where-Object { $_.Kind -eq $kind } | Select-Object -First 1
if (-not $radio) { "Error: this PC has no $What radio"; exit }
if ($State -eq 'status') { "$What is $($radio.State)"; exit }
$r = Await ($radio.SetStateAsync($(if ($State -eq 'on') { 'On' } else { 'Off' }))) $access
if ($r -eq 'Allowed') { "$What $State" } else { "Error: Windows did not allow it ($r)" }
