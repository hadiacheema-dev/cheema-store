// Only mutually exclusive transfer states can be added within one branch.
// The stock and overdue flags can each describe one of those same transfers.
const pendingStates = {
  PENDING_APPROVAL: "Transfers awaiting approval",
  DISPATCHED: "Transfers awaiting receipt",
  PARTIALLY_RECEIVED: "Partially received transfers",
};
const metrics = {
  out: ["Out of stock"], low: ["Low stock"],
  pending: Object.values(pendingStates),
  overdue: ["Overdue customer balance"],
  payments: ["Digital customer payments to review"],
  issues: ["Unresolved transfer discrepancies"],
};
const flags = { pending:"Pending stock transfers", issues:"Overdue transfers" };

export function matchesTransfer(item, group) {
  if (group === "pending") return Object.hasOwn(pendingStates,item.state) ||
    (item.kind === "STOCK" && ["DRAFT","APPROVED"].includes(item.state));
  if (group === "issues") return item.state === "DISPUTED" || item.overdue;
  return true;
}

export function attentionValues(data, key, today) {
  const historicalStock = data.end !== today && ["out","low"].includes(key);
  const branches = data.branches.map(branch => {
    const rows = data.operations.filter(row => row.section === "Attention" && row.branch === branch.name);
    const read = metric => {
      const raw = rows.find(row => row.metric === metric)?.value;
      return raw == null || !/^\d+$/.test(raw) ? null : BigInt(raw);
    };
    const values = metrics[key].map(read);
    const value = historicalStock || values.includes(null) ? null : values.reduce((sum,v) => sum + v,0n);
    return { branch, value, flag: flags[key] ? read(flags[key]) : null };
  });
  // A transfer may be reported by both endpoints. Keep branch figures separate.
  const split = Boolean(flags[key]) && branches.length > 1;
  const missing = !branches.length || branches.some(row => row.value == null);
  const total = missing || split ? null : branches.reduce((sum,row) => sum + row.value,0n);
  const active = branches.some(row => row.value > 0n || row.flag > 0n);
  return { branches, total, split, missing, active };
}
