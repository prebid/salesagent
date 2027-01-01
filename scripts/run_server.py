#!/usr/bin/env python3
"""Run the AdCP Sales Agent with HTTP transport.

Starts the unified FastAPI application via uvicorn, serving MCP, A2A,
and Admin UI from a single process.
"""

import argparse
import sys

#: The line the server prints once its socket is bound, followed by the port it got. With
#: ``--port 0`` the system picks the port, and this line is the only place it is reported.
LISTENING = "AdCP Sales Agent listening on port "


def main():
    """Run the server with configurable port."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=None, help="Listen port (default: ADCP_SALES_PORT).")
    parser.add_argument("--host", default=None, help="Bind address (default: ADCP_SALES_HOST).")
    args = parser.parse_args()

    # Initialize application with startup validation
    try:
        # Add current directory to path for imports
        sys.path.insert(0, ".")
        from src.core.startup import initialize_application

        print("Initializing AdCP Sales Agent...")
        initialize_application()
        print("Application initialization completed")

    except SystemExit:
        print("Application initialization failed - check logs")
        sys.exit(1)
    except Exception as e:
        print(f"Startup error: {e}")
        sys.exit(1)

    # initialize_application read the environment; this is the same object.
    from src.core.config import get_settings

    runtime = get_settings().runtime
    port = args.port if args.port is not None else runtime.adcp_sales_port
    host = args.host if args.host is not None else runtime.adcp_sales_host

    if runtime.is_production:
        # In production, bind to all interfaces
        host = "0.0.0.0"

    print(f"Starting AdCP Sales Agent on {host}:{port}")
    print(f"Server endpoint: http://{host}:{port}/")

    import uvicorn
    from uvicorn.config import STARTUP_FAILURE

    from src.core.logging_config import uvicorn_logging_kwargs

    try:
        # ``uvicorn.run`` for one worker, with the bind done here so the server reports the port
        # it got: a caller asking for port 0 learns it from the process that holds it, with no
        # window in which another process could take it. A failed bind exits STARTUP_FAILURE
        # inside ``bind_socket``, and a server that never started exits it below.
        config = uvicorn.Config("src.app:app", host=host, port=port, **uvicorn_logging_kwargs())
        sock = config.bind_socket()
        print(f"{LISTENING}{sock.getsockname()[1]}", flush=True)
        server = uvicorn.Server(config)
        server.run(sockets=[sock])
        if not server.started:
            sys.exit(STARTUP_FAILURE)
    except KeyboardInterrupt:
        print("\nServer stopped.")
        sys.exit(0)


if __name__ == "__main__":
    main()
