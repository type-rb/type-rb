const React = require("react");
const { QueryClient, useQuery } = require("@tanstack/react-query");
const client = new QueryClient();
const h = React.createElement;
const sample = { name: "Saturn", tags: ["rings"], extra: "opaque" };
const data = [sample];
exports.useCards = () => useQuery({
  queryKey: ["sky"], initialData: data, staleTime: Infinity, queryFn: async () => data,
}, client);
exports.Grid = React.memo(({ cards }) => {
  React.useEffect(() => count("data"), [cards]);
  return h("span", {id:"grid"}, cards.map(card => card.name).join(","));
});
exports.Chips = React.memo(({ labels }) => {
  count("memo");
  return h("span", {id:"chips"}, labels.join(","));
});
exports.Badge = ({width, size, disabled = true, children}) =>
  h("span", {id:"badge"}, [children, width, size, disabled].join("/"));
exports.Action = ({label, onClose}) => h("button", {id:label, onClick:() => onClose()}, label);
exports.useSelection = (labels, card, change) => {
  const [, update] = React.useState(0);
  React.useEffect(() => {
    count("labels");
    if (counts.labels <= 10) update(n => n+1);
  }, [labels]);
  React.useEffect(() => count("card"), [card]);
  React.useEffect(() => count("callback"), [change]);
  return card.name;
};
exports.lookup = () => sample;
exports.observe = card => {
  React.useEffect(() => count("roundtrip"), [card]);
  return card === sample ? card.extra : "wrong identity";
};
exports.append = values => { values.push("south"); };
exports.describe = values => values.map(item => item.name).join(",");
exports.show = (...args) => args.map(String).join("/");
exports.capture = (a,b) => exports.show(a(), b());
exports.reader = () => String;
exports.Formats = p => h("output", null, Object.hasOwn(p,"missing") + "/" + exports.show(p.missing, p.blank, p.both));
const reset = () => {};
exports.onReset = () => reset;
exports.isReset = callback => callback === reset ? "same" : "copy";
exports.echoKey = value => value;
exports.cacheKeys = filters => {
  const cache = new QueryClient();
  const keys = filters.map(filter => ["books", filter]);
  const [first, equal, closed, page, wide] = keys;
  const key = first[1];
  if (key.shelf !== "open" || key.cursor !== null || key.labels.zone !== "n" ||
      closed[1].shelf !== "closed" || page[1].cursor !== "2" || wide[1].labels.size !== "l")
    throw new Error("invalid public filter");
  for (const item of [first, closed, page, wide])
    cache.setQueryData(item, "entry");
  const hits = cache.getQueryCache().getAll().length;
  const match = cache.getQueryData(equal);
  void cache.invalidateQueries({queryKey:equal, exact:true, refetchType:"none"});
  const flags = keys.map(item => Number(cache.getQueryState(item).isInvalidated));
  cache.clear();
  return [hits, match, flags.join("")].join("/");
};
// The host declaration is trusted for values that need no conversion.
exports.options = () => ({queryKey: ["items", 7]});
