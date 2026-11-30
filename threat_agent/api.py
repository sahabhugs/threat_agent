"""Local-only diagnostics and debug ingestion over the same durable workflow."""
import itertools
import os
import time
import uuid

from .sandbox import FixtureRejected


def create_app(pipeline, store, debug_enabled=False, debug_pipeline=None, debug_store=None):
    from fastapi import Body, FastAPI, HTTPException
    from fastapi.responses import JSONResponse

    app = FastAPI(title='Independent Threat Assessment Agent', version='0.1.0')
    debug_offsets = itertools.count(1)
    debug_session = uuid.uuid4().hex
    if debug_enabled:
        if debug_pipeline is None or debug_store is None or debug_store is store:
            raise ValueError('debug endpoints require an isolated store and pipeline')
        if (debug_pipeline.store is not debug_store
                or debug_pipeline.service.store is not debug_store):
            raise ValueError('debug pipeline must use the isolated store')
        if (debug_store.path is not None and store.path is not None
                and debug_store.path.samefile(store.path)):
            raise ValueError('debug and shadow stores must use different files')
        debug_pipeline.recover_waiting()

    @app.get('/health/live')
    def live():
        return {'status': 'live'}

    @app.get('/health/ready')
    def ready():
        try:
            if not store.ping():
                raise RuntimeError('storage is not ready')
            if debug_enabled and not debug_store.ping():
                raise RuntimeError('debug storage is not ready')
            counts = store.counts()
            model = getattr(pipeline.service, 'model', None)
            model_loaded = model is not None
            if not model_loaded:
                raise RuntimeError('model is not loaded')
            if hasattr(model, 'ready') and not model.ready():
                raise RuntimeError('model endpoint is not reachable')
            return {'status': 'ready', 'storage': counts, 'model_loaded': True}
        except Exception as exc:
            return JSONResponse(
                status_code=503,
                content={'status': 'not_ready', 'reason': type(exc).__name__},
            )

    if debug_enabled:
        def submit(kind, suffix, event_ms, payload):
            try:
                return debug_pipeline.handle_json(
                    kind, 'debug.{}.{}'.format(debug_session, suffix),
                    0, next(debug_offsets), event_ms, _json_bytes(payload),
                )
            except FixtureRejected:
                raise HTTPException(status_code=422, detail='Only built-in sandbox fixtures are accepted')

        @app.post('/debug/v1/operations')
        def operation(event_ms: int, payload: dict = Body(...)):
            return submit('operation', 'OperationalElements', event_ms, payload)

        @app.post('/debug/v1/assess')
        def assess(payload: dict = Body(...)):
            event_ms = payload.get('timestamp', int(time.time() * 1000))
            return submit('fusion', 'MultiSrcFusData', event_ms, payload)

    return app


def _json_bytes(value):
    import json
    return json.dumps(value, ensure_ascii=False).encode('utf-8')


def main():
    import uvicorn
    from .runtime import build_runtime

    host = os.environ.get('AGENT_HTTP_HOST', '127.0.0.1')
    debug_enabled = os.environ.get('AGENT_DEBUG_ENABLED', 'false').lower() == 'true'
    if host not in ('127.0.0.1', '::1'):
        raise ValueError('the sandbox HTTP server must bind to literal loopback')
    runtime = build_runtime()
    debug_runtime = None
    try:
        if debug_enabled:
            debug_runtime = build_runtime(role='debug', model=runtime.model)
        app = create_app(
            runtime.pipeline, runtime.store, debug_enabled=debug_enabled,
            debug_pipeline=debug_runtime.pipeline if debug_runtime else None,
            debug_store=debug_runtime.store if debug_runtime else None,
        )
        uvicorn.run(app, host=host, port=int(os.environ.get('AGENT_HTTP_PORT', '8090')))
    finally:
        if debug_runtime is not None:
            debug_runtime.close()
        runtime.close()


if __name__ == '__main__':
    main()
