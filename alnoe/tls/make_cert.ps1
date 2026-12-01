param([Parameter(Mandatory = $true)][string]$OutDir)
$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

$params = New-Object System.Security.Cryptography.CngKeyCreationParameters
$params.ExportPolicy = [System.Security.Cryptography.CngExportPolicies]::AllowPlaintextExport
$params.KeyUsage = [System.Security.Cryptography.CngKeyUsages]::Signing
# On .NET Framework an UNNAMED CngKey is still written to %APPDATA%\Microsoft\Crypto\Keys under the empty name, and
# the next unnamed Create fails with "Object already exists" (measured 2026-11-26). So: a unique name, and Delete() in
# finally, so the private key never stays in the Windows key store - only in key.pem.
$keyName = 'ohm1-tls-' + [guid]::NewGuid().ToString('N')
$key = [System.Security.Cryptography.CngKey]::Create([System.Security.Cryptography.CngAlgorithm]::ECDsaP256, $keyName, $params)
try {
$ecdsa = New-Object System.Security.Cryptography.ECDsaCng($key)

$subject = New-Object System.Security.Cryptography.X509Certificates.X500DistinguishedName('CN=Ohm1 PC')
$req = New-Object System.Security.Cryptography.X509Certificates.CertificateRequest($subject, $ecdsa, [System.Security.Cryptography.HashAlgorithmName]::SHA256)
$san = New-Object System.Security.Cryptography.X509Certificates.SubjectAlternativeNameBuilder
$san.AddDnsName('localhost')
$san.AddIpAddress([System.Net.IPAddress]::Parse('127.0.0.1'))
$req.CertificateExtensions.Add($san.Build())
$cert = $req.CreateSelfSigned([DateTimeOffset]::UtcNow.AddMinutes(-5), [DateTimeOffset]::UtcNow.AddYears(10))

function To-Pem([byte[]]$der, [string]$label) {
    $b64 = [Convert]::ToBase64String($der)
    $lines = for ($i = 0; $i -lt $b64.Length; $i += 64) { $b64.Substring($i, [Math]::Min(64, $b64.Length - $i)) }
    "-----BEGIN $label-----`n" + ($lines -join "`n") + "`n-----END $label-----`n"
}
$certPem = To-Pem $cert.RawData 'CERTIFICATE'
$keyPem = To-Pem ($key.Export([System.Security.Cryptography.CngKeyBlobFormat]::Pkcs8PrivateBlob)) 'PRIVATE KEY'
[IO.File]::WriteAllText((Join-Path $OutDir 'cert.pem'), $certPem)
[IO.File]::WriteAllText((Join-Path $OutDir 'key.pem'), $keyPem)
$sha = [System.Security.Cryptography.SHA256]::Create().ComputeHash($cert.RawData)
'pin_sha256=' + (($sha | ForEach-Object { $_.ToString('x2') }) -join '')
} finally {
    $key.Delete()
}
