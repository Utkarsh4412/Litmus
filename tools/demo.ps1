# From the repository root after copying .env.example to .env.
param(
    [ValidatePattern('^[a-z0-9][a-z0-9_-]+$')][string]$ProjectName = 'litmus-demo',
    [switch]$Verify
)

$ErrorActionPreference = 'Stop'

function Invoke-Docker([string[]]$DockerArguments) {
    & docker @DockerArguments
    if ($LASTEXITCODE -ne 0) {
        throw "Docker failed (exit $LASTEXITCODE). Check the output and the demo service logs."
    }
}

$root = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $root
try {
    if (-not (Test-Path -LiteralPath '.env' -PathType Leaf)) {
        throw 'Copy .env.example to .env, then run this command again.'
    }
    $engine = & docker version --format '{{if .Server}}{{.Server.Os}}{{end}}' 2>$null
    if ($LASTEXITCODE -ne 0 -or $engine -ne 'linux') {
        throw 'Start Docker Desktop with the Linux engine, then run this command again.'
    }

    # Fill only blank entries from the template. Keep existing settings and never display the file.
    $envFile = Join-Path $root '.env'
    $original = [IO.File]::ReadAllText($envFile)
    $config = $original
    foreach ($name in @('POSTGRES_PASSWORD', 'ADMIN_KEY')) {
        $assignment = [regex]::new("(?m)^$name[ \t]*=[ \t]*(?=\r?$)")
        if ($assignment.IsMatch($config)) {
            $secret = [guid]::NewGuid().ToString('N')
            $config = $assignment.Replace($config, "$name=$secret", 1)
        } elseif ($config -notmatch "(?m)^$name[ \t]*=") {
            $secret = [guid]::NewGuid().ToString('N')
            $config = $config.TrimEnd() + [Environment]::NewLine + "$name=$secret" + [Environment]::NewLine
        }
    }
    if ($config -cne $original) {
        [IO.File]::WriteAllText($envFile, $config, [Text.UTF8Encoding]::new($false))
    }

    $compose = @('compose', '--ansi', 'never', '--env-file', '.env', '-p', $ProjectName,
        '-f', 'infra/docker-compose.yml', '-f', 'infra/docker-compose.demo.yml')
    Invoke-Docker ($compose + @('config', '--quiet'))
    Invoke-Docker ($compose + @('up', '-d', '--build', '--wait', '--wait-timeout', '180'))
    $readModel = 'from litmus.config import settings; print(settings.ollama_model)'
    $model = & docker @compose exec -T backend python -c $readModel
    if ($LASTEXITCODE -ne 0 -or $model -notmatch '^[a-zA-Z0-9][a-zA-Z0-9_.:/-]*$' -or
        $model -match '[:.-]cloud$') {
        throw 'Set OLLAMA_MODEL to a local model tag supported by Ollama.'
    }
    Invoke-Docker ($compose + @('exec', '-T', 'ollama', 'ollama', 'pull', $model))
    $seed = @('exec', '-T', 'backend', 'python', '/tools/seed_demo.py', '--graph')
    if ($Verify) { $seed += '--verify' }
    Invoke-Docker ($compose + $seed)
    Write-Output 'Litmus is ready at http://127.0.0.1:5173'
    Write-Output 'Try asking: How does BM25 rank passages?'
}
finally {
    Pop-Location
}
