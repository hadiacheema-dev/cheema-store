export const routeGrants = {
 items:['browse'], more:['browse'], summary:[], 'owner-overview':[], receipts:['pos'],
 inventory:['browse'], pricing:['prices'], sales:['pos'], payments:['verify_payments'],
 closing:['closing_submit','closing_review'], expenses:['expense_entry','expense_review'], funds:['funds_management'],
 customers:['credit_manage','pos'], suppliers:['suppliers','purchase_entry','goods_receipt','supplier_payments','purchase_returns'],
 purchases:['suppliers','purchase_entry','goods_receipt','supplier_payments','purchase_returns'],
 employees:['employees'], payroll:['attendance','payroll','own_payslips'], chakki:['chakki_entry','chakki_review','pos'],
 'branch-transfers':['transfer_dispatch','transfer_receive'], 'report-center':['financial_reports','accounting'],
 'financial-reports':['financial_reports'], reports:['accounting'], synchronization:['employees'],
 'backup-recovery':[], hardware:[], 'business-setup':[]
};
export function canVisit(employee, pathname) {
 if(pathname === '/') return true;
 const key=pathname.replace(/^\//,'').replace(/\/$/,'');
 if(!Object.hasOwn(routeGrants,key))return false;
 const grants=routeGrants[key];
 return grants.length ? grants.some(g=>employee.permissions.includes(g)) : employee.role==='OWNER';
}
export function defaultLanding(employee) {
 return employee.role==='CASHIER'&&employee.permissions.includes('pos')?'/sales':'/';
}
