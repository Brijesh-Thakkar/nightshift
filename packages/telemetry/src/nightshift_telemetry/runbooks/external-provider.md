# Checking an outside provider

## Is it them or us

Use the service graph to compare the time and errors of the call to payment-provider with the time that payment itself needs. If the provider's own span is slow, the delay is on its side. If only the caller's span is slow, look at the caller and the path between them.
