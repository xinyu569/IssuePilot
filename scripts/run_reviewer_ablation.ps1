param(
    [string[]]$TaskIds = @("answer-001", "parser-001", "slug-001", "stats-001", "cpython-114310"),
    [string]$Model = "deepseek-chat",
    [int]$MaxRetries = 2
)

$secureKey = Read-Host "DeepSeek API key" -AsSecureString
$ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureKey)
try {
    $plainKey = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr)
    $env:ISSUEPILOT_LLM_API_KEY = $plainKey
    $env:ISSUEPILOT_LLM_MODEL = $Model
    python -m issuepilot.eval.reviewer_ablation --task-ids $TaskIds --max-retries $MaxRetries
}
finally {
    if ($ptr -ne [IntPtr]::Zero) {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)
    }
    Remove-Item Env:\ISSUEPILOT_LLM_API_KEY -ErrorAction SilentlyContinue
}
