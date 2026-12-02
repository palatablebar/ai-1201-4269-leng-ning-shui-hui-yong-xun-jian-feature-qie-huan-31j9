> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 冷凝水回用巡检特征切换

园区运维巡检员用它处理冷凝回水支路巡查点，输出单位兼容或退化时的巡检点顺序。特征字段主版本提升，未知和过期读数走保守来源。

## 终端演示

```sh
PYTHONPATH=src python3 -m condensateops demo
python3 -m unittest -v
PYTHONPATH=src python3 -m condensateops seed
PYTHONPATH=src python3 -m condensateops order-walk sample_data/request.json
PYTHONPATH=src python3 -m condensateops order-walk sample_data/swap_request.json
PYTHONPATH=src python3 -m condensateops status
```

`demo` 在临时库跑完初始发布、增量、降级、回滚和复查。`seed`、`publish`、`order-walk` 与 `status` 则共享 `--db` 所指的 SQLite 台账，进程重启可继续使用。首次样本发布的预期版本为 0；同一个导入命令可以重复执行。

`sample_data/swap_request.json` 演示换表中的冷凝水支路排单：台账行用 `meter_swap` / `meter_pair` 携带新旧两块表的同刻读数。换算后只差舍入误差时，紧迫度与单表完全一致；两表实质分歧时排位取保守低值，避免虚高误报挤掉可靠急点，分歧支路仍入单，随单指引要求班组到场复测；观测截止之后的未来遥测不参与排位。规则与回归索引见 [规则和回归索引](docs/DEPTH.md) 的“换表双表排单”。

## 本机 API

```sh
docker compose up -d --build --wait
docker compose exec -T app python3 -m condensateops seed
curl -s http://127.0.0.1:18368/healthz
curl -s http://127.0.0.1:18368/routes
curl -s http://127.0.0.1:18368/api/order-walk \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer condensateops-replay-local' \
  --data-binary @sample_data/request.json
curl -s http://127.0.0.1:18368/api/order-walk \
  -H 'Content-Type: application/json' \
  -H 'Authorization: Bearer condensateops-replay-local' \
  --data-binary @sample_data/swap_request.json
docker compose down
```

如需更换本机监听端口，启动 Compose 时设置 `HTTP_PORT`。CLI 可用 `--db` 指定台账位置。

`sample_data/condensate_meter_register.json` 保存可重放的台账变更和查询请求。服务应答包含发布版本、各模块所用配置、结果和降级原因。业务字段见 [接口与数据契约](docs/SPEC.md)，业务规则与单独的回归测试见 [规则和回归索引](docs/DEPTH.md)。
