# OptiFlow — Docker deployment (HQ + shop node)

Builds the same code into two containers: a central HQ node and one shop
node that syncs to it over the compose network.

    cd docker
    docker compose up -d

    HQ:    http://localhost:8001   (admin / OptiFlow#Admin1 — forced change on first login)
    Shop:  http://localhost:8002

Each node stores its SQLite database in a named docker volume mounted at
`/app/data` (see the volumes at the bottom of docker-compose.yml), so data
survives rebuilds. Add more shop services by copying the `shop-a` block.

The shop node uses `config-shop.yaml` (baked into the image) and syncs to
`http://hq:8001` every 60 seconds (store-and-forward; see the Sync Console
in the app). Override anything with environment variables:

    OPTIFLOW_MODE            hq | shop
    OPTIFLOW_DB              database path inside the container
    OPTIFLOW_CONFIG          config file path
    OPTIFLOW_CENTRAL_URL     HQ base URL for shop sync
    OPTIFLOW_SYNC_INTERVAL   seconds between sync attempts
    OPTIFLOW_BASE_PATH       serve under a sub-path (reverse proxy)

Build only the image: `docker build -t optiflow:2.15.0 .`
