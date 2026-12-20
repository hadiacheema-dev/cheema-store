// text-localized
import {T} from "./ui/Language";
import { lazy, Suspense } from "react";
import { BrowserRouter, Routes, Route } from "react-router-dom";
import MainLayout from "./layouts/MainLayout";
import Dashboard from "./pages/Dashboard";
import Items from "./pages/Items";
import More from "./pages/More";
import "./App.css";

const Inventory = lazy(() => import("./pages/Inventory"));
const PriceManagement = lazy(() => import("./pages/PriceManagement"));
const Employees = lazy(() => import("./pages/Employees"));
const PointOfSale = lazy(() => import("./pages/PointOfSale"));
const PaymentManagement = lazy(() => import("./pages/PaymentManagement"));
const Purchases = lazy(() => import("./pages/Purchases").then(module => ({default: module.Purchases})));
const Suppliers = lazy(() => import("./pages/Purchases").then(module => ({default: module.Suppliers})));
const Funds = lazy(() => import("./pages/Funds"));
const FinancialReports = lazy(() => import("./pages/FinancialReports"));
const Expenses = lazy(() => import("./pages/Expenses"));
const Accounting = lazy(() => import("./pages/Accounting"));
const DailyClosing = lazy(() => import("./pages/DailyClosing"));
const Chakki = lazy(() => import("./pages/Chakki"));
const Payroll = lazy(() => import("./pages/Payroll"));
const Customers = lazy(() => import("./pages/Customers"));
const Synchronization = lazy(() => import("./pages/Synchronization"));
const BranchTransfers = lazy(() => import("./pages/BranchTransfers"));
const CentralOwnerPortal = lazy(() => import("./pages/CentralOwnerDashboard"));
const BackupRecovery = lazy(() => import("./pages/BackupRecovery"));
const HardwareSettings = lazy(() => import("./pages/HardwareSettings"));
const BusinessSetup = lazy(() => import("./pages/BusinessSetup"));
const SimpleReports = lazy(() => import("./pages/SimpleReports"));
const OwnerDashboard = lazy(() => import("./pages/OwnerDashboard"));
const ReportCenter = lazy(() => import("./pages/ReportCenter"));

const routes = {items:Items, more:More, summary:SimpleReports, receipts:PointOfSale, "owner-overview":OwnerDashboard,
  inventory:Inventory, pricing:PriceManagement, closing:DailyClosing, payroll:Payroll,
  employees:Employees, payments:PaymentManagement, sales:PointOfSale, purchases:Purchases,
  chakki:Chakki, customers:Customers, suppliers:Suppliers, expenses:Expenses, funds:Funds,
  "financial-reports":FinancialReports, reports:Accounting, synchronization:Synchronization,
  "branch-transfers":BranchTransfers, "backup-recovery":BackupRecovery,
  hardware:HardwareSettings,"business-setup":BusinessSetup,"report-center":ReportCenter};

export default function App() {
  return <BrowserRouter>
    <Routes>
      <Route path="/central-owner/*" element={
        <Suspense fallback={<p role="status"><T>{"Loading central owner portal…"}</T></p>}><CentralOwnerPortal /></Suspense>
      } />
      <Route element={<MainLayout />}>
      <Route index element={<Dashboard />} />
      <Route path="owner/login" element={<Dashboard />} />
      <Route path="staff/login" element={<Dashboard />} />
      {Object.entries(routes).map(([path, Page]) => <Route key={path} path={path} element={
        <Suspense fallback={<p role="status"><T>{"Loading page…"}</T></p>}><Page /></Suspense>
      } />)}
      </Route>
    </Routes>
  </BrowserRouter>;
}
