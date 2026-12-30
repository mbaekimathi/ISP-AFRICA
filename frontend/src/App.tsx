import { useEffect } from "react";
import { Boxes, UserRound } from "lucide-react";
import { BrowserRouter, Navigate, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { ClientLayout } from "@/components/layout/ClientLayout";
import { EmployeeLayout } from "@/components/layout/EmployeeLayout";
import { InstallAppBanner } from "@/components/layout/InstallAppBanner";
import { PublicLayout } from "@/components/layout/PublicLayout";
import { CompanyAdvertsPage } from "@/pages/employee/CompanyAdvertsPage";
import { CompanyCommunicationStatusPage } from "@/pages/employee/CompanyCommunicationStatusPage";
import { CompanyCommunicationsPage } from "@/pages/employee/CompanyCommunicationsPage";
import { CompanyHrPage } from "@/pages/employee/CompanyHrPage";
import { CompanyNotificationsPage } from "@/pages/employee/CompanyNotificationsPage";
import { CompanyNotificationSettingsPage } from "@/pages/employee/CompanyNotificationSettingsPage";
import { CompanyGatewayControlsPage } from "@/pages/employee/CompanyGatewayControlsPage";
import { CompanyGatewayPage } from "@/pages/employee/CompanyGatewayPage";
import { CompanyPackagesPage } from "@/pages/employee/CompanyPackagesPage";
import { CompanyProfilePage } from "@/pages/employee/CompanyProfilePage";
import { CompanyPaymentsPage } from "@/pages/employee/CompanyPaymentsPage";
import { EmployeeAccountPage } from "@/pages/employee/EmployeeAccountPage";
import { EmployeeDashboardPage } from "@/pages/employee/EmployeeDashboardPage";
import { IspClientsPage } from "@/pages/employee/IspClientsPage";
import { EmployeeLoginPage } from "@/pages/employee/EmployeeLoginPage";
import { EmployeeReviewsPage } from "@/pages/employee/EmployeeReviewsPage";
import { EmployeeSignUpPage } from "@/pages/employee/EmployeeSignUpPage";
import { SystemPerformancePage } from "@/pages/employee/SystemPerformancePage";
import { ExpensesPage } from "@/pages/ExpensesPage";
import { AccountPage } from "@/pages/AccountPage";
import { AccountsPage } from "@/pages/AccountsPage";
import { AccountSettingsPage } from "@/pages/AccountSettingsPage";
import { BillingsPage } from "@/pages/BillingsPage";
import { BillingResetConfirmPage } from "@/pages/BillingResetConfirmPage";
import { GatewayLedgerPage } from "@/pages/GatewayLedgerPage";
import { GatewaySettingsPage } from "@/pages/GatewaySettingsPage";
import { ClientsPage } from "@/pages/ClientsPage";
import { ClientOnboardPage } from "@/pages/ClientOnboardPage";
import { ClientStaffDashboardPage } from "@/pages/ClientStaffDashboardPage";
import { ClientStaffPage } from "@/pages/ClientStaffPage";
import { ClientPerformanceSettingsPage, ClientStaffPerformanceDetailPage, ClientStaffPerformancePage } from "@/pages/ClientStaffPerformancePage";
import { ChatPage } from "@/pages/ChatPage";
import { ClientTicketReportPage } from "@/pages/ClientTicketReportPage";
import { ClientTicketsPage } from "@/pages/ClientTicketsPage";
import { ClientUsagePage } from "@/pages/ClientUsagePage";
import { PayrollAccountPage, PayrollPage } from "@/pages/PayrollPage";
import { WifiPaymentPage } from "@/pages/WifiPaymentPage";
import { HotspotClientPage } from "@/pages/HotspotClientPage";
import { ImportClientsPage } from "@/pages/ImportClientsPage";
import { PppoeCustomerPage } from "@/pages/PppoeCustomerPage";
import { PppoeCustomerTransactionsPage } from "@/pages/PppoeCustomerTransactionsPage";
import { PppoeRemoteAccessPage } from "@/pages/PppoeRemoteAccessPage";
import { PppoeRegisterPage } from "@/pages/PppoeRegisterPage";
import { IspAdvertsPage } from "@/pages/IspAdvertsPage";
import { IspCompanyPage } from "@/pages/IspCompanyPage";
import { RemoteAccessSettingsPage } from "@/pages/RemoteAccessSettingsPage";
import { IspThemePage } from "@/pages/IspThemePage";
import { IspPackagePage } from "@/pages/IspPackagePage";
import { CommunicationStatusPage } from "@/pages/CommunicationStatusPage";
import { IspCommunicationsPage } from "@/pages/IspCommunicationsPage";
import { IspNotificationsPage } from "@/pages/IspNotificationsPage";
import { IspNotificationSettingsPage } from "@/pages/IspNotificationSettingsPage";
import { IspPaymentsPage } from "@/pages/IspPaymentsPage";
import { DashboardPage, LegacyDashboardRedirect } from "@/pages/DashboardPage";
import { MikrotikLivePage } from "@/pages/MikrotikLivePage";
import { MikrotikHotspotPage, MikrotikPortPage, MikrotikPppoePage, MikrotikRecoveryPage, MikrotikRouterSetupPage } from "@/pages/MikrotikSetupPages";
import { MikrotiksPage } from "@/pages/MikrotiksPage";
import { MikrotikActionConfirmPage } from "@/pages/MikrotikActionConfirmPage";
import { PayoutDestinationConfirmPage } from "@/pages/PayoutDestinationConfirmPage";
import { LoginPage } from "@/pages/LoginPage";
import { OnboardMikrotikPage } from "@/pages/OnboardMikrotikPage";
import { ReviewsPage } from "@/pages/ReviewsPage";
import { SectionPage } from "@/pages/SectionPage";
import { SignUpPage } from "@/pages/SignUpPage";
import { StockMovementPage } from "@/pages/StockMovementPage";
import { StockPage } from "@/pages/StockPage";
import { AboutPage } from "@/pages/public/AboutPage";
import { FeaturesPage } from "@/pages/public/FeaturesPage";
import { HowItWorksPage } from "@/pages/public/HowItWorksPage";
import { SolutionsPage } from "@/pages/public/SolutionsPage";
import { TopPage } from "@/pages/public/TopPage";
import { DemoPage, PrivacyPage, TermsPage } from "@/pages/SitePages";
import { getPwa } from "@/lib/pwa";
import { AuthProvider } from "@/providers/AuthProvider";
import { EmployeeAuthProvider } from "@/providers/EmployeeAuthProvider";
import { TunnelAlertProvider } from "@/providers/TunnelAlertProvider";

/* The OS bakes a launch URL into each installed copy at install time (and iOS
   home-screen apps keep the page open at add-time), so a stale start_url can
   still land here long after the manifest moved to /login — on first load an
   installed session opens on the login page instead of the landing page. */
function InstalledAppEntry() {
  const navigate = useNavigate();
  const { pathname } = useLocation();

  useEffect(() => {
    if (!getPwa().installed) return;
    if (pathname === "/" || pathname === "/top") {
      navigate("/login", { replace: true });
    }
    // Launch-path check only — later in-app visits to /top stay allowed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return null;
}

const portalRoles = ["isp-technician", "isp-customercare", "isp-manager", "isp-sales"] as const;

const clientPages = (
  <>
    <Route path="dashboard" element={<DashboardPage />} />
    <Route path="tickets" element={<ClientTicketsPage />} />
    <Route path="tickets/report" element={<ClientTicketReportPage />} />
    <Route path="chat" element={<ChatPage />} />
    <Route path="mikrotiks" element={<MikrotiksPage />} />
    <Route path="mikrotiks/onboard" element={<OnboardMikrotikPage />} />
    <Route path="mikrotiks/import-clients" element={<ImportClientsPage />} />
    <Route path="mikrotiks/:deviceId/ports" element={<MikrotikPortPage />} />
    <Route path="mikrotiks/:deviceId/pppoe" element={<MikrotikPppoePage />} />
    <Route path="mikrotiks/:deviceId/hotspot" element={<MikrotikHotspotPage />} />
    <Route path="mikrotiks/:deviceId/setup" element={<MikrotikRouterSetupPage />} />
    <Route path="mikrotiks/:deviceId/recovery" element={<MikrotikRecoveryPage />} />
    <Route path="mikrotiks/:deviceId" element={<MikrotikLivePage />} />
    <Route path="pppoe/register" element={<PppoeRegisterPage />} />
    <Route path="pppoe/:subscriberId" element={<PppoeCustomerPage />} />
    <Route path="pppoe/:subscriberId/transactions" element={<PppoeCustomerTransactionsPage />} />
    <Route path="pppoe/:subscriberId/remote-access" element={<PppoeRemoteAccessPage />} />
    <Route path="clients" element={<ClientsPage key="pppoe" kind="pppoe" />} />
    <Route path="clients/payments" element={<WifiPaymentPage kind="pppoe" />} />
    <Route path="clients/usage" element={<ClientUsagePage kind="pppoe" />} />
    <Route path="clients/hotspot" element={<ClientsPage key="hotspot" kind="hotspot" />} />
    <Route path="clients/hotspot/payments" element={<WifiPaymentPage kind="hotspot" />} />
    <Route path="clients/hotspot/usage" element={<ClientUsagePage kind="hotspot" />} />
    <Route path="hotspot/:purchaseId" element={<HotspotClientPage />} />
    <Route path="hr" element={<ClientStaffPage view="all" />} />
    <Route path="hr/pending" element={<ClientStaffPage view="pending" />} />
    <Route path="hr/payroll" element={<PayrollPage />} />
    <Route path="hr/payroll/:staffId" element={<PayrollAccountPage />} />
    <Route path="hr/performance" element={<ClientStaffPerformancePage />} />
    <Route path="hr/performance/settings" element={<ClientPerformanceSettingsPage />} />
    <Route path="hr/performance/:staffId" element={<ClientStaffPerformanceDetailPage />} />
    <Route path="accounts" element={<AccountsPage />} />
    <Route path="accounts/expenses" element={<ExpensesPage />} />
    <Route path="stock" element={<StockPage />} />
    <Route path="stock/movement" element={<StockMovementPage />} />
    <Route path="billings" element={<BillingsPage />} />
    <Route path="billings/gateway" element={<GatewayLedgerPage />} />
    <Route path="billings/gateway/settings" element={<GatewaySettingsPage />} />
    <Route path="account" element={<AccountPage />} />
    <Route path="account/settings" element={<AccountSettingsPage />} />
    <Route path="account/settings/isp-company" element={<IspCompanyPage />} />
    <Route path="account/settings/isp-company/company" element={<IspCompanyPage />} />
    <Route path="account/settings/isp-company/profile" element={<Navigate to="/account/settings/isp-company" replace />} />
    <Route path="account/settings/isp-company/theme" element={<IspThemePage />} />
    <Route path="account/settings/isp-package" element={<IspPackagePage />} />
    <Route path="account/settings/isp-payments" element={<IspPaymentsPage />} />
    <Route path="account/settings/isp-communications" element={<CommunicationStatusPage />} />
    <Route path="account/settings/isp-communications/:channel" element={<IspCommunicationsPage />} />
    <Route path="account/settings/isp-notifications" element={<IspNotificationsPage />} />
    <Route path="account/settings/isp-notifications/settings" element={<IspNotificationSettingsPage />} />
    <Route path="account/settings/remote-access" element={<RemoteAccessSettingsPage />} />
    <Route path="account/settings/isp-adverts" element={<IspAdvertsPage />} />
    <Route path="reviews" element={<ReviewsPage />} />
  </>
);

export function App() {
  return (
    <BrowserRouter>
      <AuthProvider>
        <EmployeeAuthProvider>
        <TunnelAlertProvider>
        <Routes>
          <Route element={<PublicLayout />}>
            <Route path="/" element={<Navigate to="/top" replace />} />
            <Route path="/top" element={<TopPage />} />
            <Route path="/features" element={<FeaturesPage />} />
            <Route path="/solutions" element={<SolutionsPage />} />
            <Route path="/how-it-works" element={<HowItWorksPage />} />
            <Route path="/about" element={<AboutPage />} />
            <Route path="/demo" element={<DemoPage />} />
            <Route path="/login" element={<LoginPage />} />
            <Route path="/signup" element={<SignUpPage />} />
            <Route path="/privacy" element={<PrivacyPage />} />
            <Route path="/terms" element={<TermsPage />} />
          </Route>
          <Route path="/confirm/mikrotik/:token" element={<MikrotikActionConfirmPage />} />
          <Route path="/confirm/billing-reset/:token" element={<BillingResetConfirmPage />} />
          <Route path="/confirm/payout-destination/:token" element={<PayoutDestinationConfirmPage />} />
          <Route element={<ClientLayout />}>
            <Route path="/dashboard/:code" element={<LegacyDashboardRedirect />} />
            {clientPages}
          </Route>
          <Route path="/:code" element={<ClientLayout />}>
            <Route index element={<Navigate to="dashboard" replace />} />
            {clientPages}
          </Route>
          <Route path="/isp-technician/:code" element={<ClientLayout />}>
            <Route index element={<Navigate to="dashboard" replace />} />
            <Route path="dashboard" element={<ClientStaffDashboardPage />} />
            <Route path="tickets" element={<ClientTicketsPage />} />
            <Route path="tickets/report" element={<ClientTicketReportPage />} />
            <Route path="chat" element={<ChatPage />} />
            <Route path="onboard" element={<ClientOnboardPage />} />
            <Route
              path="materials"
              element={
                <SectionPage
                  title="Materials"
                  description="Routers, cables and installation gear assigned to you."
                  icon={<Boxes className="h-6 w-6" />}
                />
              }
            />
            <Route path="faulty" element={<ClientTicketsPage kind="fault" />} />
            <Route
              path="account"
              element={
                <SectionPage
                  title="My account"
                  description="Your staff account, role and sign-in details."
                  icon={<UserRound className="h-6 w-6" />}
                />
              }
            />
            <Route path="*" element={<Navigate to="dashboard" replace />} />
          </Route>
          <Route path="/isp-customercare/:code" element={<ClientLayout />}>
            <Route index element={<Navigate to="dashboard" replace />} />
            <Route path="dashboard" element={<ClientStaffDashboardPage />} />
            <Route path="tickets" element={<ClientTicketsPage />} />
            <Route path="tickets/report" element={<ClientTicketReportPage />} />
            <Route path="chat" element={<ChatPage />} />
            <Route path="clients" element={<ClientsPage key="pppoe" kind="pppoe" />} />
            <Route path="clients/hotspot" element={<ClientsPage key="hotspot" kind="hotspot" />} />
            <Route path="accounts" element={<AccountsPage />} />
            <Route path="accounts/expenses" element={<ExpensesPage />} />
            <Route path="stock" element={<StockPage />} />
            <Route path="stock/movement" element={<StockMovementPage />} />
            <Route path="account/settings/isp-communications" element={<CommunicationStatusPage />} />
            <Route path="*" element={<Navigate to="dashboard" replace />} />
          </Route>
          <Route path="/isp-sales/:code" element={<ClientLayout />}>
            <Route index element={<Navigate to="dashboard" replace />} />
            <Route path="dashboard" element={<ClientStaffDashboardPage />} />
            <Route path="tickets" element={<ClientTicketsPage />} />
            <Route path="tickets/report" element={<ClientTicketReportPage />} />
            <Route path="chat" element={<ChatPage />} />
            <Route path="*" element={<Navigate to="dashboard" replace />} />
          </Route>
          {portalRoles
            .filter((role) => role !== "isp-technician" && role !== "isp-customercare" && role !== "isp-sales")
            .map((role) => (
              <Route key={role} path={`/${role}/:code`} element={<ClientLayout />}>
                <Route index element={<Navigate to="dashboard" replace />} />
                <Route path="dashboard" element={<ClientStaffDashboardPage />} />
                <Route path="tickets" element={<ClientTicketsPage />} />
                <Route path="tickets/report" element={<ClientTicketReportPage />} />
                <Route path="chat" element={<ChatPage />} />
                <Route path="*" element={<Navigate to="dashboard" replace />} />
              </Route>
            ))}
          <Route element={<EmployeeLayout />}>
            <Route path="/:role/:code/dashboard" element={<EmployeeDashboardPage />} />
            <Route path="/:role/:code/performance" element={<SystemPerformancePage />} />
            <Route path="/:role/:code/clients" element={<IspClientsPage />} />
            <Route path="/:role/:code/hr" element={<CompanyHrPage />} />
            <Route path="/:role/:code/account" element={<EmployeeAccountPage />} />
            <Route path="/:role/:code/company-settings" element={<SectionPage title="Company settings" />} />
            <Route path="/:role/:code/company-settings/profile" element={<CompanyProfilePage />} />
            <Route path="/:role/:code/company-settings/profile/profile" element={<CompanyProfilePage />} />
            <Route path="/:role/:code/company-settings/profile/theme" element={<SectionPage title="COMPANY THEME" />} />
            <Route path="/:role/:code/company-settings/packages" element={<CompanyPackagesPage />} />
            <Route path="/:role/:code/company-settings/payments" element={<CompanyPaymentsPage />} />
            <Route path="/:role/:code/company-settings/billings" element={<SectionPage title="COMPANY BILLINGS" />} />
            <Route path="/:role/:code/company-settings/billings/gateway" element={<CompanyGatewayPage />} />
            <Route path="/:role/:code/company-settings/billings/gateway/charges" element={<CompanyGatewayControlsPage />} />
            <Route path="/:role/:code/company-settings/communications" element={<CompanyCommunicationStatusPage />} />
            <Route path="/:role/:code/company-settings/communications/:channel" element={<CompanyCommunicationsPage />} />
            <Route path="/:role/:code/company-settings/adverts" element={<CompanyAdvertsPage />} />
            <Route path="/:role/:code/company-settings/notifications" element={<CompanyNotificationsPage />} />
            <Route path="/:role/:code/company-settings/notifications/settings" element={<CompanyNotificationSettingsPage />} />
            <Route path="/:role/:code/reviews" element={<EmployeeReviewsPage />} />
          </Route>
          <Route path="/employee" element={<EmployeeLayout />}>
            <Route index element={<Navigate to="login" replace />} />
            <Route path="dashboard" element={<EmployeeDashboardPage />} />
            <Route path=":code/dashboard" element={<EmployeeDashboardPage />} />
            <Route path="clients" element={<IspClientsPage />} />
            <Route path="hr" element={<CompanyHrPage />} />
            <Route path="login" element={<EmployeeLoginPage />} />
            <Route path="signup" element={<EmployeeSignUpPage />} />
            <Route path="account" element={<EmployeeAccountPage />} />
            <Route path="settings" element={<Navigate to="/employee/company-settings" replace />} />
            <Route path="company-settings" element={<SectionPage title="Company settings" />} />
            <Route path="company-settings/profile" element={<CompanyProfilePage />} />
            <Route path="company-settings/profile/profile" element={<CompanyProfilePage />} />
            <Route path="company-settings/profile/theme" element={<SectionPage title="COMPANY THEME" />} />
            <Route path="company-settings/packages" element={<CompanyPackagesPage />} />
            <Route path="company-settings/payments" element={<CompanyPaymentsPage />} />
            <Route path="company-settings/billings" element={<SectionPage title="COMPANY BILLINGS" />} />
            <Route path="company-settings/billings/gateway" element={<CompanyGatewayPage />} />
            <Route path="company-settings/billings/gateway/charges" element={<CompanyGatewayControlsPage />} />
            <Route path="company-settings/communications" element={<CompanyCommunicationStatusPage />} />
            <Route path="company-settings/communications/:channel" element={<CompanyCommunicationsPage />} />
            <Route path="company-settings/adverts" element={<CompanyAdvertsPage />} />
            <Route path="company-settings/notifications" element={<CompanyNotificationsPage />} />
            <Route path="company-settings/notifications/settings" element={<CompanyNotificationSettingsPage />} />
            <Route path="company-settings/isp-notifications" element={<Navigate to="/employee/company-settings/notifications" replace />} />
            <Route path="company-settings/isp-company" element={<Navigate to="/employee/company-settings/profile" replace />} />
            <Route path="company-settings/isp-package" element={<Navigate to="/employee/company-settings/packages" replace />} />
            <Route path="company-settings/isp-payments" element={<Navigate to="/employee/company-settings/payments" replace />} />
            <Route path="company-settings/isp-communications" element={<Navigate to="/employee/company-settings/communications" replace />} />
            <Route path="reviews" element={<EmployeeReviewsPage />} />
          </Route>
          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
        <InstalledAppEntry />
        <InstallAppBanner />
        </TunnelAlertProvider>
        </EmployeeAuthProvider>
      </AuthProvider>
    </BrowserRouter>
  );
}
