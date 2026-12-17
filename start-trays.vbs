' start-trays.vbs - launch all tray indicators silently via pythonw (no consoles).
Set sh = CreateObject("WScript.Shell")
base = sh.ExpandEnvironmentStrings("%USERPROFILE%") & "\Dev\tray-indicators\"
pyw  = sh.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\Programs\Python\Python311\pythonw.exe"
' retired 2026-12-17: hudkit bar chip covers it
' sh.Run """" & pyw & """ """ & base & "vault_git_light.py""", 0, False
sh.Run """" & pyw & """ """ & base & "dirty_repos_light.py""", 0, False
' retired 2026-12-17: hudkit bar chip covers it
' sh.Run """" & pyw & """ """ & base & "homestead_light.py""", 0, False
sh.Run """" & pyw & """ """ & base & "machine_health_light.py""", 0, False
sh.Run """" & pyw & """ """ & base & "usage_light.py""", 0, False
