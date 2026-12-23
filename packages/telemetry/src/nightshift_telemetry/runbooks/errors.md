# Checking errors

## Find who fails first

Use get_service_graph and look for edges whose error share rose. Follow them away from the alerting service until a service fails without a failing dependency. Compare the times too, because a cause can't start after its effect.

## Read the kind of error

Use search_logs on the failing service, and look at new messages first. The exception class says a lot. A timeout means that the other side was slow or silent. A refused connection means that nothing listened there.

## Look for repeated attempts

Compare the number of calls on an edge before and after the onset with the number of requests at the gateway. If the calls grew much more than the requests, attempts are being repeated, which adds load.
