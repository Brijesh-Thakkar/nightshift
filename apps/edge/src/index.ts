import { handleApi } from "./proxy";

export default {
  fetch: (request, env) => handleApi(request, env),
} satisfies ExportedHandler<Env>;
