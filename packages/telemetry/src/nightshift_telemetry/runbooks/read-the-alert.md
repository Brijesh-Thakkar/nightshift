# Reading the alert

## Start with the alert and what is recorded

Call get_alert_context first. Note which objective is missed, when the alert fired and the estimated onset. The alerting service is where users noticed the problem. It is often not where the problem began.

Look at the services without metrics, logs or traces. A service that is silent needs an explanation too.

## Is there a problem at all

An alert can come from a real rise in traffic, a harmless release or a short disturbance that healed. Compare the request rate, the error rate and the latency with the time before the onset. If everything returned to normal by itself and nothing else is abnormal, say so.
