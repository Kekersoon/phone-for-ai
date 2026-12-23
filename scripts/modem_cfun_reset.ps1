$log = 'C:\Users\Public\modem_recover_log.txt'
"CFUN RESET START $(Get-Date -Format o)" | Set-Content $log
$at = New-Object System.IO.Ports.SerialPort 'COM5', 115200, 'None', 8, 'One'
$at.ReadTimeout = 1000
try {
  $at.Open()
  Start-Sleep -Milliseconds 400
  $at.DiscardInBuffer()
  $at.Write("AT+CFUN=1,1`r")
  Start-Sleep -Milliseconds 1000
  "CFUN sent, tail: $($at.ReadExisting())" | Add-Content $log
  $at.Close()
} catch {
  "CFUN send error: $($_.Exception.Message)" | Add-Content $log
  try { $at.Close() } catch {}
}
# modem reboots and re-registers; wait, then probe on a fresh port open
Start-Sleep -Seconds 25
$at2 = New-Object System.IO.Ports.SerialPort 'COM5', 115200, 'None', 8, 'One'
$at2.ReadTimeout = 1000
try {
  $at2.Open()
  Start-Sleep -Milliseconds 500
  $at2.DiscardInBuffer()
  $at2.Write("AT+CPCMFRM=1`r")
  Start-Sleep -Milliseconds 800
  "CPCMFRM=1 -> $($at2.ReadExisting())" | Add-Content $log
  $at2.Write("AT+CEREG?`r")
  Start-Sleep -Milliseconds 800
  "CEREG -> $($at2.ReadExisting())" | Add-Content $log
  $at2.Close()
} catch {
  "probe error: $($_.Exception.Message)" | Add-Content $log
  try { $at2.Close() } catch {}
}
"CFUN RESET END" | Add-Content $log
