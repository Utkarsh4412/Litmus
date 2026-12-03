param(
    [switch]$Quick,
    [ValidatePattern('^[a-z0-9][a-z0-9_-]{0,39}$')][string]$RunId = ''
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$ollama = 'litmus-benchmark-ollama'
$image = 'litmus-benchmark:local'

function Invoke-Docker([string[]]$DockerArguments) {
    & docker @DockerArguments
    if ($LASTEXITCODE -ne 0) {
        throw "Docker benchmark command failed with exit $LASTEXITCODE."
    }
}

Push-Location -LiteralPath $root
try {
    $engine = & docker version --format '{{if .Server}}{{.Server.Os}}{{end}}' 2>$null
    if ($LASTEXITCODE -ne 0 -or $engine -ne 'linux') {
        throw 'Start Docker Desktop with its Linux engine.'
    }
    $running = & docker inspect --format '{{.State.Running}}' $ollama 2>$null
    if ($LASTEXITCODE -ne 0) {
        Invoke-Docker @('run', '-d', '--name', $ollama, '-p', '127.0.0.1:11434:11434',
            '--env', 'OLLAMA_NO_CLOUD=1', '--env', 'OLLAMA_NUM_PARALLEL=1',
            '--mount', 'source=litmus-benchmark-models,target=/root/.ollama',
            'ollama/ollama:0.40.18')
    } elseif ($running -ne 'true') {
        Invoke-Docker @('start', $ollama)
    }
    Invoke-Docker @('exec', $ollama, 'ollama', 'pull', 'qwen3:0.6b')
    & docker image inspect litmus-backend-dev:ci *> $null
    if ($LASTEXITCODE -ne 0) {
        Invoke-Docker @('build', '--target', 'dev', '-t', 'litmus-backend-dev:ci', 'backend')
    }
    Invoke-Docker @('build', '-t', $image, '-f', 'infra/benchmark.Dockerfile', '.')
    $argsForRun = @('run', '--no-healthcheck', '--network', "container:$ollama",
        '--env', 'GIT_OPTIONAL_LOCKS=0', '--env', 'OMP_NUM_THREADS=2',
        '--env', 'MKL_NUM_THREADS=2', '--env', 'OPENBLAS_NUM_THREADS=1',
        '--label', "com.litmus.benchmark.run=$RunId", '--mount',
        "type=bind,source=$root,target=/bench", '--mount',
        'type=volume,source=litmus-benchmark-checkpoints,target=/bench/.benchmark-cache/runs,volume-nocopy',
        $image, 'python', 'tools/benchmark.py')
    if ($Quick) { $argsForRun += '--quick' }
    if ($RunId) { $argsForRun += @('--run-id', $RunId) }
    Invoke-Docker $argsForRun
}
finally {
    Pop-Location
}
