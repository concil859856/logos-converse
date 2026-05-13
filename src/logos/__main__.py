import logging

from .bot import build_application, make_pipeline_factory
from .config import load_config
from .ralph import resume_on_startup
from .send_queue import SendQueue


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


async def _on_startup(app) -> None:
    config = app.bot_data["config"]
    queue: SendQueue = app.bot_data["send_queue"]
    factory = make_pipeline_factory(config, queue)
    resumed = await resume_on_startup(config, factory, queue.send_text)
    if resumed:
        logging.getLogger(__name__).info("resumed %d loop(s) on startup", resumed)


def main() -> None:
    setup_logging()
    config = load_config()
    app = build_application(config, post_init=_on_startup)
    app.run_polling()


if __name__ == "__main__":
    main()
