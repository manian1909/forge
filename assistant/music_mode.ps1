# Press YouTube Music's "Song" or "Video" switch above the player, in the open YouTube Music tab.
# Input (environment): JARVIS_MODE = Song or Video.
# Output: "DONE", "ALREADY" (that one was already on), "NOTAB" (no YouTube Music tab) or "NOSWITCH" (this song has no switch).
# Windows UI Automation, like reuse_tab.ps1: no admin rights, no extension, no debugging port.
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
Add-Type @"
using System; using System.Runtime.InteropServices;
public class Fg2 { [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
                   [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int n);
                   [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h); }
"@
$AE = [System.Windows.Automation.AutomationElement]
$CT = [System.Windows.Automation.ControlType]
$mode = $env:JARVIS_MODE
$root = $AE::RootElement
$wins = $root.FindAll('Children', (New-Object System.Windows.Automation.PropertyCondition($AE::ClassNameProperty, 'Chrome_WidgetWin_1')))
$best = $null
foreach ($w in $wins) {
    $tabs = $w.FindAll('Descendants', (New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, $CT::TabItem)))
    foreach ($t in $tabs) {
        if ($t.Current.Name -like '*YouTube Music*') {
            $playing = $t.Current.Name -like '*Audio playing*'
            if ($null -eq $best -or ($playing -and -not $best.playing)) { $best = @{ win = $w; tab = $t; playing = $playing } }
        }
    }
}
if ($null -eq $best) { 'NOTAB'; exit }
$h = [IntPtr]$best.win.Current.NativeWindowHandle
if ([Fg2]::IsIconic($h)) { [Fg2]::ShowWindow($h, 9) | Out-Null }
[Fg2]::SetForegroundWindow($h) | Out-Null
$best.tab.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select()
# the page's accessibility tree fills in a moment after the tab is shown
$hit = $null
for ($i = 0; $i -lt 10 -and -not $hit; $i++) {
    Start-Sleep -Milliseconds 300
    $all = $best.win.FindAll('Descendants', (New-Object System.Windows.Automation.PropertyCondition($AE::NameProperty, $mode)))
    foreach ($e in $all) {
        $type = $e.Current.ControlType
        if ($type -eq $CT::Button -or $type -eq $CT::TabItem -or $type -eq $CT::RadioButton -or $type -eq $CT::ListItem) { $hit = $e; break }
    }
}
if (-not $hit) { 'NOSWITCH'; exit }
$tog = $null
if ($hit.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$tog)) {   # how YouTube Music shows it
    if ($tog.Current.ToggleState -eq [System.Windows.Automation.ToggleState]::On) { 'ALREADY'; exit }
    $tog.Toggle(); 'DONE'; exit
}
$sel = $null
if ($hit.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$sel)) {
    if ($sel.Current.IsSelected) { 'ALREADY'; exit }
    $sel.Select(); 'DONE'; exit
}
$inv = $null
if ($hit.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$inv)) { $inv.Invoke(); 'DONE'; exit }
'NOSWITCH'
