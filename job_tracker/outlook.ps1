param([Parameter(Mandatory=$true)][string]$Request)
$ErrorActionPreference = 'Stop'
$submissionStarted = $false
try {
$r = Get-Content -LiteralPath $Request -Raw -Encoding UTF8 | ConvertFrom-Json
$outlook = New-Object -ComObject Outlook.Application
$ns = $outlook.GetNamespace('MAPI')
$account = @($ns.Accounts | Where-Object { $_.SmtpAddress -ieq $r.sender })
if ($account.Count -ne 1) { throw 'Configured Outlook sender account not found uniquely' }
$sent = $account[0].DeliveryStore.GetDefaultFolder(5)

function Find-Receipt {
    $escaped = $r.subject.Replace("'", "''")
    $items = $sent.Items.Restrict("[Subject] = '$escaped'")
    foreach ($item in $items) {
        if ($item.Sent -ne $true) { continue }
        if (-not $r.token -and $item.SentOn.ToUniversalTime() -lt [DateTime]::Parse($r.since).ToUniversalTime()) { continue }
        if ($r.token -and $item.BillingInformation -ne $r.token) { continue }
        $recipients = @($item.Recipients)
        if ($recipients.Count -ne 1) { continue }
        $address = $recipients[0].Address
        if ($address -ine $r.recipient) { continue }
        foreach ($attachment in $item.Attachments) {
            if ($attachment.FileName -ne [IO.Path]::GetFileName($r.csv)) { continue }
            $verify = Join-Path ([IO.Path]::GetTempPath()) ([Guid]::NewGuid().ToString() + '.csv')
            try {
                $attachment.SaveAsFile($verify)
                $sha = [Security.Cryptography.SHA256]::Create()
                try {
                    $hash = [BitConverter]::ToString($sha.ComputeHash([IO.File]::ReadAllBytes($verify))).Replace('-', '')
                    if ($hash -eq $r.sha256) {
                        return @{ verified=$true; entry_id=$item.EntryID; sent_at=$item.SentOn.ToUniversalTime().ToString('o') }
                    }
                } finally { $sha.Dispose() }
            } finally { if (Test-Path -LiteralPath $verify) { Remove-Item -LiteralPath $verify } }
        }
    }
    return $null
}

$receipt = Find-Receipt
if (-not $receipt -and $r.action -eq 'send') {
    $message = $outlook.CreateItem(0)
    $message.SendUsingAccount = $account[0]
    $message.To = $r.recipient
    $message.Subject = $r.subject
    $message.BillingInformation = $r.token
    $message.HTMLBody = [IO.File]::ReadAllText($r.html, [Text.Encoding]::UTF8)
    [void]$message.Attachments.Add($r.csv)
    if (-not $message.Recipients.ResolveAll()) { throw 'Outlook could not resolve recipient' }
    $submissionStarted = $true
    $message.Send()
    $ns.SendAndReceive($false)
    for ($i=0; $i -lt 12 -and -not $receipt; $i++) {
        Start-Sleep -Seconds 5
        $receipt = Find-Receipt
    }
}
if ($receipt) { $receipt | ConvertTo-Json -Compress }
else { @{ verified=$false } | ConvertTo-Json -Compress }
} catch {
    @{ verified=$false; definitely_not_submitted=(-not $submissionStarted); error=$_.Exception.Message } |
        ConvertTo-Json -Compress
}
