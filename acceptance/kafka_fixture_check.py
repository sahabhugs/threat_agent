"""Independent observer for a fresh, network-isolated synthetic fixture broker."""
import asyncio
import json

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, TopicPartition
from threat_agent.sandbox import ERROR_TOPIC, GROUP_ID, INPUT_TOPICS, RESULT_TOPIC, fixture_document


async def main():
    broker = "127.0.0.1:9092"
    producer = AIOKafkaProducer(bootstrap_servers=broker)
    reader = AIOKafkaConsumer(bootstrap_servers=broker, group_id=GROUP_ID, enable_auto_commit=False)
    await producer.start()
    try:
        await reader.start()
        try:
            inputs = []
            for kind, payload in [
                ("operation", fixture_document("operation")),
                ("fusion", {}),
                ("fusion", fixture_document("fusion")),
            ]:
                record = await producer.send_and_wait(INPUT_TOPICS[kind], json.dumps(payload).encode())
                inputs.append([record.topic, record.partition, record.offset])
            print(json.dumps({"inputs": inputs}), flush=True)
            assert [item[2] for item in inputs] == [0, 0, 1]
            for topic, expected in [(ERROR_TOPIC, inputs[1]), (RESULT_TOPIC, inputs[2])]:
                partition = TopicPartition(topic, 0)
                reader.assign([partition])
                reader.seek(partition, 0)
                message = await asyncio.wait_for(reader.getone(partition), timeout=600)
                doc = json.loads(message.value)
                source = doc["source"]
                assert [source["topic"], source["partition"], source["offset"]] == expected
                assert dict(message.headers)["agent-message-id"].decode() == doc["message_id"]
                if topic == ERROR_TOPIC:
                    assert doc["error_code"] == "SANDBOX_FIXTURE_REJECTED"
                    assert set(doc) == {"source", "message_id", "error_code", "schema_version"}
                else:
                    assert doc["agent"]["human_review_required"] is True
                print(json.dumps({"topic": topic, "offset": message.offset, "source": source,
                                  "message_id": doc["message_id"], "status": doc.get("agent", {}).get("status"),
                                  "code": doc.get("error_code") or doc["agent"].get("error_code"),
                                  "detail": doc.get("agent", {}).get("detail")}), flush=True)
                if topic == RESULT_TOPIC:
                    assert (doc["agent"]["status"], doc["agent"].get("error_code")) == (
                        "REQUIRES_REVIEW", "NO_SENSOR_EVIDENCE"
                    ), "unexpected outcome for the built-in no-sensor fixture"
                    assert not {"level", "risk_score", "key_factors"}.intersection(doc["agent"])
            for name in INPUT_TOPICS.values():
                tp = TopicPartition(name, 0)
                committed = await reader.committed(tp)
                end = (await reader.end_offsets([tp]))[tp]
                print(json.dumps({"topic": name, "committed": committed, "end": end}), flush=True)
                assert end == committed
        finally:
            await reader.stop()
    finally:
        await producer.stop()


if __name__ == "__main__":
    asyncio.run(main())
