param(
    [Parameter(Mandatory=$true)][string]$Model,
    [Parameter(Mandatory=$true)][string]$ReportDir,
    [string]$AgentImage = 'agent-fixture-smoke:offline-acceptance',
    [string]$BrokerImage = 'apache/kafka:3.9.1'
)
$ErrorActionPreference = 'Stop'
function Run-Docker {
    & docker @args
    if ($LASTEXITCODE -ne 0) { throw "Docker command failed ($LASTEXITCODE): $($args[0])" }
}
if (Test-Path $ReportDir) { throw 'Choose a new report directory.' }
$out = (New-Item -ItemType Directory -Path $ReportDir).FullName
$modelPath = (Resolve-Path $Model).Path
$prefix = 'fixture-accept-' + [guid]::NewGuid().ToString('N').Substring(0,10)
$broker = "$prefix-broker"
$agent = "$prefix-agent"
$tests = (Resolve-Path "$PSScriptRoot/../tests").Path
$smoke = (Resolve-Path "$PSScriptRoot/../scripts/local_model_smoke.py").Path
$observer = (Resolve-Path "$PSScriptRoot/kafka_fixture_check.py").Path
$started = @()
try {
    $manifest = [ordered]@{
        utc = [datetime]::UtcNow.ToString('o')
        engine = (Run-Docker version --format '{{.Server.Version}} {{.Server.Os}}/{{.Server.Arch}}')
        agent_id = (Run-Docker image inspect --format '{{.Id}}' $AgentImage)
        broker_id = (Run-Docker image inspect --format '{{.Id}}' $BrokerImage)
        model = [IO.Path]::GetFileName($modelPath)
        sha256 = (Get-FileHash -LiteralPath $modelPath).Hash
        container_prefix = $prefix
    }
    $manifest | ConvertTo-Json | Set-Content "$out/manifest.json" -Encoding UTF8
    Run-Docker run -d --pull=never --network none --name $broker -e KAFKA_NODE_ID=1 -e 'KAFKA_PROCESS_ROLES=broker,controller' -e KAFKA_CONTROLLER_QUORUM_VOTERS=1@127.0.0.1:9093 -e 'KAFKA_LISTENERS=PLAINTEXT://127.0.0.1:9092,CONTROLLER://127.0.0.1:9093' -e KAFKA_ADVERTISED_LISTENERS=PLAINTEXT://127.0.0.1:9092 -e KAFKA_CONTROLLER_LISTENER_NAMES=CONTROLLER -e KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR=1 $BrokerImage
    $started += $broker
    Run-Docker create --pull=never --network "container:$broker" --name $agent -e AGENT_MODEL_BACKEND=llama_cpp -e AGENT_MODEL_PATH=/fixture.gguf -e AGENT_KAFKA_BOOTSTRAP=127.0.0.1:9092 $AgentImage python -m threat_agent.kafka_app
    $started += $agent
    Run-Docker cp $modelPath "${agent}:/fixture.gguf"
    Run-Docker cp $observer "${agent}:/app/accept_check.py"
    Run-Docker cp $tests "${agent}:/app/tests"
    Run-Docker start $agent
    Run-Docker exec $agent mkdir -p /app/scripts /docs/接口示例
    Run-Docker cp $smoke "${agent}:/app/scripts/local_model_smoke.py"
    foreach ($sample in '多源数据融合威胁评估请求示例.json','作战要素请求示例.json') {
        $samplePath = (Resolve-Path "$PSScriptRoot/../../docs/接口示例/$sample").Path
        Run-Docker cp $samplePath "${agent}:/docs/接口示例/$sample"
    }
    Run-Docker exec $agent python -VV | Set-Content "$out/python.txt"
    Run-Docker exec $agent python -m pip freeze | Set-Content "$out/dependencies.txt"
    & docker exec $agent python /app/accept_check.py | Tee-Object "$out/kafka.jsonl"
    $kafkaExit = $LASTEXITCODE
    # Capture each suite independently so a failed smoke check does not hide regressions.
    & docker exec $agent sh -c 'python -B -m unittest discover -s /app/tests -v 2>&1' | Out-File "$out/tests.txt" -Encoding utf8
    $testExit = $LASTEXITCODE
    & docker exec $agent python /app/scripts/local_model_smoke.py --model /fixture.gguf | Tee-Object "$out/model.txt"
    $smokeExit = $LASTEXITCODE
    @{kafka=$kafkaExit; tests=$testExit; smoke=$smokeExit} | ConvertTo-Json | Set-Content "$out/exit-codes.json"
    if ($kafkaExit -or $testExit -or $smokeExit) { throw 'See recorded exit codes and test evidence.' }
} finally {
    $ErrorActionPreference = 'Continue'
    if ($started -contains $agent) { & docker logs --tail 20 $agent 2>&1 | Out-File "$out/agent-log.txt" -Encoding utf8 }
    foreach ($name in $started) { & docker stop $name | Out-Null }
}
