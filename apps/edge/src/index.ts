import { handleBundle } from "./bundles";
import { handleApi } from "./proxy";

export default {
  fetch: (request, env) =>
    new URL(request.url).pathname.startsWith("/bundles/")
      ? handleBundle(request, env)
      : handleApi(request, env),
} satisfies ExportedHandler<Env>;
