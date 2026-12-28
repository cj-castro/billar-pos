import { Routes, Route, Navigate, useLocation } from 'react-router-dom'
import { useAuthStore } from './stores/authStore'
import LoginPage from './pages/LoginPage'
import FloorMapPage from './pages/FloorMapPage'
import TicketPage from './pages/TicketPage'
import KitchenQueuePage from './pages/KitchenQueuePage'
import BarQueuePage from './pages/BarQueuePage'
import ManagerDashboard from './pages/manager/ManagerDashboard'
import ReportsHub, { LegacyReportsRedirect } from './pages/manager/ReportsHub'
import BarCountPage from './pages/manager/BarCountPage'
import InventoryPage from './pages/manager/InventoryPage'
import MenuManagementPage from './pages/manager/MenuManagementPage'
import UsersPage from './pages/manager/UsersPage'
import PoolTableConfigPage from './pages/manager/PoolTableConfigPage'
import CashSessionPage from './pages/manager/CashSessionPage'
import TableManagementPage from './pages/manager/TableManagementPage'
import SettingsPage from './pages/manager/SettingsPage'
import ModifiersPage from './pages/manager/ModifiersPage'
import PromotionsPage from './pages/manager/PromotionsPage'
import LicenseBanner from './components/LicenseBanner'
import LicenseLockPage from './pages/LicenseLockPage'
import TeamBonusPage from './pages/TeamBonusPage'
import { useLicense } from './components/LicenseSettings'
import ReceiptPreviewModal from './components/ReceiptPreviewModal'
import { SocketProvider } from './hooks/useSocket'

function RequireAuth({ children, roles }: { children: React.ReactNode; roles?: string[] }) {
  const user = useAuthStore((s) => s.user)
  if (!user) return <Navigate to="/login" replace />
  if (roles && !roles.includes(user.role)) return <Navigate to="/floor" replace />
  return <>{children}</>
}

export default function App() {
  const user = useAuthStore((s) => s.user)
  const { pathname } = useLocation()
  // The license query only runs when logged in; a locked install shows the lock page everywhere but /login.
  const { data: lic } = useLicense(!!user)
  if (user && lic?.stage === 'locked' && pathname !== '/login') {
    return <LicenseLockPage />
  }

  return (
    <SocketProvider>
      {pathname !== '/login' && <LicenseBanner />}
      <ReceiptPreviewModal />
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/floor" element={<RequireAuth><FloorMapPage /></RequireAuth>} />
        <Route path="/ticket/:id" element={<RequireAuth><TicketPage /></RequireAuth>} />
        <Route path="/queue/kitchen" element={<RequireAuth roles={['KITCHEN_STAFF','BAR_STAFF','WAITER','MANAGER','ADMIN']}><KitchenQueuePage /></RequireAuth>} />
        <Route path="/queue/bar" element={<RequireAuth roles={['KITCHEN_STAFF','BAR_STAFF','WAITER','MANAGER','ADMIN']}><BarQueuePage /></RequireAuth>} />
        <Route path="/meta" element={<RequireAuth><TeamBonusPage /></RequireAuth>} />
        <Route path="/manager" element={<RequireAuth roles={['MANAGER','ADMIN']}><ManagerDashboard /></RequireAuth>} />
        {/* Reportes (batch D3): six pages for the owner; Analítica and the old Reportes live inside. */}
        <Route path="/manager/reportes" element={<RequireAuth roles={['ADMIN']}><ReportsHub /></RequireAuth>} />
        <Route path="/manager/reportes/:page" element={<RequireAuth roles={['ADMIN']}><ReportsHub /></RequireAuth>} />
        <Route path="/manager/reportes/:page/:sub" element={<RequireAuth roles={['ADMIN']}><ReportsHub /></RequireAuth>} />
        <Route path="/manager/reports" element={<RequireAuth roles={['ADMIN']}><LegacyReportsRedirect kind="report" /></RequireAuth>} />
        <Route path="/manager/inventory" element={<RequireAuth roles={['MANAGER','ADMIN']}><InventoryPage /></RequireAuth>} />
        <Route path="/manager/bar-count" element={<RequireAuth roles={['MANAGER','ADMIN']}><BarCountPage /></RequireAuth>} />
        <Route path="/manager/menu" element={<RequireAuth roles={['MANAGER','ADMIN']}><MenuManagementPage /></RequireAuth>} />
        <Route path="/manager/users" element={<RequireAuth roles={['MANAGER','ADMIN']}><UsersPage /></RequireAuth>} />
        <Route path="/manager/pool-config" element={<RequireAuth roles={['MANAGER','ADMIN']}><PoolTableConfigPage /></RequireAuth>} />
        <Route path="/manager/tables" element={<RequireAuth roles={['MANAGER','ADMIN']}><TableManagementPage /></RequireAuth>} />
        <Route path="/manager/cash" element={<RequireAuth roles={['MANAGER','ADMIN']}><CashSessionPage /></RequireAuth>} />
        <Route path="/manager/settings" element={<RequireAuth roles={['MANAGER','ADMIN']}><SettingsPage /></RequireAuth>} />
        <Route path="/manager/modifiers" element={<RequireAuth roles={['MANAGER','ADMIN']}><ModifiersPage /></RequireAuth>} />
        <Route path="/manager/promotions" element={<RequireAuth roles={['MANAGER','ADMIN']}><PromotionsPage /></RequireAuth>} />
        <Route path="/manager/safe" element={<Navigate to="/manager/reportes/caja/caja-fuerte" replace />} />
        {/* Old addresses → their new place in Reportes (bookmarks keep working). */}
        <Route path="/manager/earnings" element={<Navigate to="/manager/reportes/rentabilidad/resultado" replace />} />
        <Route path="/manager/analytics" element={<RequireAuth roles={['ADMIN']}><LegacyReportsRedirect kind="analytics" /></RequireAuth>} />
        <Route path="*" element={<Navigate to={user ? '/floor' : '/login'} replace />} />
      </Routes>
    </SocketProvider>
  )
}
