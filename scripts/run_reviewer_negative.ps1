param(
    [string[]]$TaskIds = @("semantic-comment-001"),
    [string]$Model = "deepseek-chat"
)

$secureKey = Read-Host "DeepSeek API key" -AsSecureString
$ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureKey)
try {
    $plainKey = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr)
    $env:ISSUEPILOT_LLM_API_KEY = $plainKey
    $env:ISSUEPILOT_LLM_MODEL = $Model
    python -m issuepilot.eval.reviewer_only --tasks benchmark/reviewer_negative --task-ids $TaskIds
}
finally {
    if ($ptr -ne [IntPtr]::Zero) {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)
    }
    Remove-Item Env:\ISSUEPILOT_LLM_API_KEY -ErrorAction SilentlyContinue
}
