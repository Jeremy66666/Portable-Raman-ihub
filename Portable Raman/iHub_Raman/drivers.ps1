$ErrorActionPreference = 'Stop'
if (-not [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    $elevated = Start-Process -FilePath "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -ArgumentList ('-NoProfile -ExecutionPolicy RemoteSigned -File "' + $PSCommandPath + '"') -Verb RunAs -WindowStyle Hidden -Wait -PassThru
    exit $elevated.ExitCode
}
$jobs = @(
    @('APT\APT USB Driver','5E2CE9DCE08F2F252C10E42713CAE9953FB24CD46C078FF50989CF13303B88F5','0BC085E664C759502BED1063E249A3D89344B8163D513FA10962B0589007809E','USB\VID_0403&PID_FAF0\*'),
    @('Hamamatsu\winusb2.0wrraman','6E900BD343BB2141A4A97D46CEEA3B85B93F9AC8627B1633B1B73B5D6481DE9E','8032AAE5DFC7EB52B42DD53D02FEB5F5A26B5FFAC9B450C6CB72A6E86214FF2A','USB\VID_0661&PID_294C\*')
)
$errors = 0
$log = Join-Path $PSScriptRoot 'driver-results.txt'
Get-Date | Out-File -FilePath $log -Encoding utf8
foreach ($job in $jobs) {
    try {
        $prefix = Join-Path $PSScriptRoot ('vendor\drivers\' + $job[0])
        $device = @(Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -like $job[3] -and $_.Status -ne 'OK' })
        if (!$device) { continue }
        if ((Get-FileHash -LiteralPath "$prefix.inf").Hash -ne $job[1] -or
            (Get-FileHash -LiteralPath "$prefix.cat").Hash -ne $job[2] -or
            (Get-AuthenticodeSignature -LiteralPath "$prefix.cat").Status -ne 'Valid') { throw 'Unverified package' }
        & "$env:SystemRoot\System32\pnputil.exe" /add-driver "$prefix.inf" /install | Out-File -FilePath $log -Encoding utf8 -Append
        if ($LASTEXITCODE -ne 0) { throw "PnPUtil exit $LASTEXITCODE" }
    } catch {
        $errors++
        "$($job[0]) $($_.Exception.Message)" | Out-File -FilePath $log -Encoding utf8 -Append
    }
}
exit $errors
