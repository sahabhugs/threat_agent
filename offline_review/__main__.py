import argparse
from functools import partial
from pathlib import Path

import uvicorn

from .app import create_app
from .language import gguf_classifier, local_classifier
from threat_agent.runtime import _store_path


def main():
    parser = argparse.ArgumentParser(description="启动离线模拟评估复核页")
    parser.add_argument("--port", type=int, default=8091)
    parser.add_argument("--db", type=Path, default=None)
    model = parser.add_mutually_exclusive_group()
    model.add_argument("--model-path", type=Path, help="直接加载本机 GGUF 做问句分类")
    model.add_argument("--model-url", help="可选的本机 OpenAI-compatible 分类接口")
    parser.add_argument("--model-id")
    args = parser.parse_args()
    if bool(args.model_url) != bool(args.model_id):
        parser.error("--model-url 和 --model-id 需要同时提供")
    classify = None
    try:
        if args.model_path:
            classify = gguf_classifier(args.model_path)
        elif args.model_url:
            classify = local_classifier(args.model_url, args.model_id)
    except (ValueError, OSError, ImportError) as error:
        parser.error(str(error))
    uvicorn.run(create_app(args.db or _store_path("shadow"), interpret_extra=classify,
                           summarize=partial(classify, summary=True) if classify else None),
                host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
