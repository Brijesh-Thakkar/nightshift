// Customers of the shop: they browse, fill a basket or place an order.
//
// Visit number N always does the same, whichever virtual user runs it, because every
// choice comes from the seed and N. Only the cart and order keys also depend on when the
// run started. Otherwise a second run would repeat the first one's orders.

import exec from "k6/execution";
import http from "k6/http";
import { sleep } from "k6";

const traffic = JSON.parse(open("./traffic.json"));
const catalogue = JSON.parse(open("./catalogue.json"));
const gateway = __ENV.GATEWAY_URL;

const weights = catalogue.map((_, rank) => 1 / (rank + traffic.popularity_offset));
const totalWeight = weights.reduce((sum, weight) => sum + weight, 0);

const requestsPerVisit = Object.entries(traffic.visits).reduce(
  (sum, [name, share]) => sum + share * traffic.requests_per_visit[name],
  0,
);
const visitsPerMinute = (60 * traffic.requests_per_second) / requestsPerVisit;
const hourSeconds = (traffic.day_minutes * 60) / 24;

function visitsAt(hour) {
  return Math.round(visitsPerMinute * traffic.hours[hour % 24]);
}

const stages = [];
for (let hour = 1; hour <= 24 * traffic.days; hour++) {
  stages.push({
    duration: `${hourSeconds * 1000}ms`,
    target: visitsAt(traffic.first_hour + hour),
  });
}

export const options = {
  scenarios: {
    visits: {
      executor: "ramping-arrival-rate",
      startRate: visitsAt(traffic.first_hour),
      timeUnit: "1m",
      preAllocatedVUs: 60,
      maxVUs: 200,
      stages,
    },
  },
  discardResponseBodies: true,
  // A product's or a cart's ID in the name would make a new time series for each.
  systemTags: ["status", "method", "name", "scenario"],
};

// mulberry32: a small generator that needs one 32-bit number as its state.
function generator(seed) {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let mixed = Math.imul(state ^ (state >>> 15), state | 1);
    mixed ^= mixed + Math.imul(mixed ^ (mixed >>> 7), mixed | 61);
    return ((mixed ^ (mixed >>> 14)) >>> 0) / 4294967296;
  };
}

function pick(random, list) {
  return list[Math.floor(random() * list.length)];
}

function popularItem(random) {
  let left = random() * totalWeight;
  for (let rank = 0; rank < weights.length; rank++) {
    left -= weights[rank];
    if (left < 0) return catalogue[rank];
  }
  return catalogue[catalogue.length - 1];
}

function productOf(random, item) {
  const number = item.first + Math.floor(random() * 20);
  return `P${String(number).padStart(5, "0")}`;
}

function searchFor(random, item) {
  const choice = random();
  if (choice < 0.7) return item.name;
  if (choice < 0.92) return `${pick(random, traffic.styles)} ${item.name}`;
  return pick(random, traffic.other_searches);
}

function hex(random, length) {
  let text = "";
  while (text.length < length) text += Math.floor(random() * 16).toString(16);
  return text;
}

function uuid(random) {
  return [8, 4, 4, 4, 12].map((length) => hex(random, length)).join("-");
}

export function setup() {
  return { started: Date.now() % 4294967296 };
}

export default function ({ started }) {
  const number = exec.scenario.iterationInTest;
  const random = generator(Math.imul(traffic.seed ^ number, 0x9e3779b1) ^ number);
  // A separate generator, so the start time changes the IDs and nothing else.
  const ids = generator(Math.imul(started ^ number, 0x85ebca6b) + number);
  const headers = {
    "Content-Type": "application/json",
    "User-Agent": pick(random, traffic.user_agents),
  };
  const [shortest, longest] = traffic.think_seconds;
  const think = () => sleep(shortest + random() * (longest - shortest));

  const get = (path, name) =>
    http.get(`${gateway}${path}`, { headers, tags: { name } });
  const put = (path, body, name) =>
    http.put(`${gateway}${path}`, JSON.stringify(body), { headers, tags: { name } });
  const post = (path, body, name, key) =>
    http.post(`${gateway}${path}`, JSON.stringify(body), {
      headers: { ...headers, "Idempotency-Key": key },
      responseType: "text",
      tags: { name },
    });

  const item = popularItem(random);
  const visit = {
    random,
    item,
    think,
    get,
    put,
    post,
    search: `/api/products?q=${encodeURIComponent(searchFor(random, item))}`,
    cart: `/api/carts/${uuid(ids)}`,
    key: hex(ids, 32),
  };
  const choice = random();
  if (choice < traffic.visits.browse) browse(visit);
  else if (choice < traffic.visits.browse + traffic.visits.basket) basket(visit);
  else order(visit);
}

function browse({ random, item, think, get, search }) {
  get(search, "search");
  think();
  get(`/api/products/${productOf(random, item)}`, "product");
  think();
  get(`/api/products/${productOf(random, item)}`, "product");
}

function basket({ random, item, think, get, put, search, cart }) {
  const product = productOf(random, item);
  get(search, "search");
  think();
  get(`/api/products/${product}`, "product");
  think();
  const quantity = pick(random, traffic.quantities);
  put(`${cart}/items/${product}`, { quantity }, "add to cart");
  think();
  get(cart, "cart");
}

function order({ random, item, think, get, put, post, search, cart, key }) {
  let product = productOf(random, item);
  get(search, "search");
  think();
  get(`/api/products/${product}`, "product");
  for (let line = 0; line < traffic.lines_per_order; line++) {
    think();
    const quantity = pick(random, traffic.quantities);
    put(`${cart}/items/${product}`, { quantity }, "add to cart");
    product = productOf(random, popularItem(random));
  }
  get(cart, "cart");
  think();
  const body = { cart_id: cart.split("/").pop() };
  if (random() < traffic.delivery_note_share) {
    body.delivery_note = pick(random, traffic.delivery_notes);
  }
  const answer = post("/api/orders", body, "place order", key);
  if (answer.status === 201) {
    get(`/api/orders/${answer.json("order_id")}`, "read order");
  }
}
