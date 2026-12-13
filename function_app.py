"""Azure Functions entry point: binds triggers to the handlers in `router/`."""
import azure.functions as func

from router import handlers

# Endpoints authenticate with their own tokens (see handlers), not function keys.
app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)


@app.route(route="ingest/{source}", methods=["POST"])
def ingest(req: func.HttpRequest) -> func.HttpResponse:
    return handlers.ingest(req)


@app.route(route="ack/{id}", methods=["GET", "POST"])
def ack(req: func.HttpRequest) -> func.HttpResponse:
    return handlers.ack(req)


@app.route(route="alerts", methods=["GET"])
def alerts(req: func.HttpRequest) -> func.HttpResponse:
    return handlers.alerts(req)


@app.route(route="health", methods=["GET"])
def health(req: func.HttpRequest) -> func.HttpResponse:
    return handlers.health(req)


@app.timer_trigger(schedule="0 * * * * *", arg_name="timer", run_on_startup=False)
def tick(timer: func.TimerRequest) -> None:
    handlers.tick()
