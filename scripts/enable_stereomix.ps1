# Enable a disabled "Stereo Mix" recording endpoint by flipping its
# DeviceState in the registry (the endpoint may be present but disabled,
# in which case no audio API can open it). Run elevated.
#
# NOTE: the endpoint GUID below is MACHINE-SPECIFIC - it is the Stereo Mix
# device instance on the original machine. Find yours under
# HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Capture
# (look for the key whose Properties name your Stereo Mix device) and
# substitute it before running. A reboot may be required before audio
# APIs can open the endpoint after enabling it this way.

$ErrorActionPreference = 'Stop'

# --- enable SeTakeOwnership + SeRestore privileges for this process ---
$sig = @'
using System;
using System.Runtime.InteropServices;
public static class Priv {
  [StructLayout(LayoutKind.Sequential)] public struct LUID { public uint LowPart; public int HighPart; }
  [StructLayout(LayoutKind.Sequential)] public struct TP { public uint Count; public LUID Luid; public uint Attr; }
  [DllImport("advapi32.dll", SetLastError=true)] static extern bool OpenProcessToken(IntPtr h, uint acc, out IntPtr tok);
  [DllImport("advapi32.dll", SetLastError=true)] static extern bool LookupPrivilegeValue(string sys, string name, out LUID luid);
  [DllImport("advapi32.dll", SetLastError=true)] static extern bool AdjustTokenPrivileges(IntPtr tok, bool dis, ref TP newState, uint len, IntPtr prev, IntPtr ret);
  [DllImport("kernel32.dll")] static extern IntPtr GetCurrentProcess();
  public static void Enable(string name) {
    IntPtr tok; OpenProcessToken(GetCurrentProcess(), 0x28, out tok);
    LUID luid; LookupPrivilegeValue(null, name, out luid);
    TP tp = new TP { Count = 1, Luid = luid, Attr = 0x2 };
    AdjustTokenPrivileges(tok, false, ref tp, 0, IntPtr.Zero, IntPtr.Zero);
  }
}
'@
Add-Type -TypeDefinition $sig
[Priv]::Enable('SeTakeOwnershipPrivilege')
[Priv]::Enable('SeRestorePrivilege')

$guid = '{3efcef5e-c7dd-48fe-9241-27be3ad9236e}'
$path = "SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Capture\$guid"

$admins = New-Object System.Security.Principal.SecurityIdentifier('S-1-5-32-544')

# take ownership of the key and its Properties subkey
foreach ($sub in @($path, "$path\Properties")) {
  $key = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($sub,
    [Microsoft.Win32.RegistryKeyPermissionCheck]::ReadWriteSubTree,
    [System.Security.AccessControl.RegistryRights]::TakeOwnership)
  $acl = $key.GetAccessControl()
  $acl.SetOwner($admins)
  $key.SetAccessControl($acl)
  $rule = New-Object System.Security.AccessControl.RegistryAccessRule($admins,
    [System.Security.AccessControl.RegistryRights]::FullControl,
    [System.Security.AccessControl.AccessControlType]::Allow)
  $acl = $key.GetAccessControl()
  $acl.AddAccessRule($rule)
  $key.SetAccessControl($acl)
  $key.Close()
  "ownership+ACL set: $sub"
}

$key = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($path, $true)
$key.SetValue('DeviceState', 1, [Microsoft.Win32.RegistryValueKind]::DWord)
$now = $key.GetValue('DeviceState')
$key.Close()
"DeviceState now: $now"

Restart-Service Audiosrv -Force
Start-Sleep -Seconds 3
Import-Module AudioDeviceCmdlets
Get-AudioDevice -List | Where-Object Type -eq 'Recording' | ForEach-Object { "$($_.Index) default=$($_.Default) $($_.Name)" }
