"""Shadow publisher; never writes to the operational threat topic."""
import hashlib
import json

from .sandbox import RESULT_TOPIC


class ShadowRunner:
    def __init__(self, service, publish, result_topic=RESULT_TOPIC):
        if result_topic != RESULT_TOPIC:
            raise ValueError('runner output is restricted to the sandbox result topic')
        self.service, self.publish, self.result_topic = service, publish, result_topic
        self.seen = set()

    def operation(self, document, effective_ms):
        self.service.accept_operation(document, effective_ms)

    def fusion(self, document):
        digest = hashlib.sha256(json.dumps(document, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if digest in self.seen:
            return None
        result = self.service.assess(document)
        body = json.dumps({'schema_version': 'agent-threat-v1', 'agent': result,
                           'compatibility': result.get('compatibility')}, ensure_ascii=False).encode('utf-8')
        key = f"{document['reportingStation']}:{document['target_id']}".encode('utf-8')
        self.publish(self.result_topic, key, body)
        self.seen.add(digest)
        return result
