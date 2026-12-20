import test from 'node:test';
import assert from 'node:assert/strict';
import {defaultLanding,canVisit} from './routeAccess.js';
test('cashier starts at POS without granting permission to another role',()=>{
 assert.equal(defaultLanding({role:'CASHIER',permissions:['browse','pos']}),'/sales');
 for(const role of ['OWNER','BRANCH_MANAGER','CHAKKI_WORKER'])assert.equal(defaultLanding({role,permissions:['browse']}),'/');
 assert.equal(defaultLanding({role:'CASHIER',permissions:['browse']}),'/');
 assert.equal(canVisit({role:'CHAKKI_WORKER',permissions:['browse','chakki_entry']},'/sales'),false);
 assert.equal(canVisit({role:'CASHIER',permissions:['browse','pos']},'/employees'),false);
});
test('owner-only pages stay closed to every staff role',()=>{
 const everything=['browse','pos','inventory','stock','expense_entry','expense_review','closing_review','credit_manage'];
 for(const role of ['BRANCH_MANAGER','CASHIER','CHAKKI_WORKER'])for(const page of ['/summary','/owner-overview','/financial-reports','/reports','/funds','/pricing','/employees','/backup-recovery'])
  assert.equal(canVisit({role,permissions:everything},page),false,role+page);
 assert.equal(canVisit({role:'OWNER',permissions:['browse']},'/summary'),true);
});
