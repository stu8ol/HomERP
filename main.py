
from sqlalchemy import text

from erp.database import engine, DATABASE_PATH
from erp.logging_config import setup_logging
from erp.database import Base
from erp.models import Product, Batch
from erp.inventory import print_inventory


logger = setup_logging()


def main():
    logger.info("HomERP starting")

    try:
        with engine.connect() as connection:
            version = connection.execute(
                text("SELECT sqlite_version()")
            ).scalar()

        logger.info("Database connected successfully")
        logger.debug("SQLite version: %s", version)
        logger.debug("Database location: %s", DATABASE_PATH)

    except Exception:
        logger.exception("Database connection failed")
        raise

    logger.info("HomERP finished")

    Base.metadata.create_all(bind=engine)
    logger.info("Database tables initialised")

    print_inventory()


if __name__ == "__main__":
    main()

