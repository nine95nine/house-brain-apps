import os
import signal
import threading

from . import VERSION
from .runtime import Runtime
from .store import Store
from .transport import Client
from .web import server


def main():
    client, store, stop = Client(os.environ.get('SUPERVISOR_TOKEN')), Store(), threading.Event()
    runtime = Runtime(client, store)
    web = server(runtime, client, store)
    threading.Thread(target=runtime.run, args=(stop,), daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: (stop.set(), threading.Thread(target=web.shutdown, daemon=True).start()))
    print('family_map', VERSION, 'started, read only', flush=True)
    web.serve_forever()


if __name__ == '__main__':
    main()
