// One list for the side menu, the phone bar and the More page.
const ownerMain=[["Home","/"],["New Sale","/sales"],["Items","/items"],["Reports","/summary"],["Udhaar","/customers"],["Expenses","/expenses"],["Staff","/employees"]];
const ownerPhone=["/","/summary","/items","/employees"];
const staffMain=[["New Sale","/sales"],["Receipts","/receipts"],["Items","/items"],["Udhaar","/customers"],["Expenses","/expenses"],["Daily Closing","/closing"]];
const moreGroups=[
  ["Shop",[["New Sale","/sales"],["Udhaar","/customers"],["Expenses","/expenses"],["Receipts","/receipts"],["Daily Closing","/closing"],["Check online payments","/payments"]]],
  ["Stock",[["Purchases","/purchases"],["Suppliers","/suppliers"],["Atta Chakki","/chakki"],["Branch Transfers","/branch-transfers"]]],
  ["Money",[["Salaries and attendance","/payroll"],["Cash and bank accounts","/funds"],["Detailed reports","/report-center"]]],
  ["Settings",[["Backup and Recovery","/backup-recovery"],["Printer and scanner","/hardware"],["Business Setup","/business-setup"],["Synchronization","/synchronization"]]],
];

export function menuFor(employee,canVisit){
  const allowed=items=>items.filter(([,path])=>canVisit(employee,path));
  const owner=employee.role==="OWNER";
  const main=owner?ownerMain:allowed(staffMain);
  if(employee.role==="CHAKKI_WORKER")main.unshift(["Home","/"],["Atta Chakki","/chakki"]);
  else if(employee.role==="BRANCH_MANAGER")main.unshift(["Home","/"]);
  // On a computer the side menu already shows the main pages, so More repeats them on phones only.
  const groups=moreGroups.map(([title,items])=>[title,allowed(items).map(([name,path])=>[name,path,main.some(item=>item[1]===path)])])
    .filter(([,items])=>items.length);
  const extra=groups.some(([,items])=>items.some(([,,shown])=>!shown));
  const phone=owner?ownerPhone:main.slice(0,main.length+(extra?1:0)>5?4:5).map(([,path])=>path);
  return {main,phone,groups,extra,more:extra||main.length>phone.length};
}
