import { Link, Navigate, Outlet, useLocation } from 'react-router-dom'
import { ShieldAlert } from 'lucide-react'
import { useAuth } from '../../context/AuthContext'

export default function ProtectedRoute({ allowedRoles = null }) {
  const { isAuthenticated, isLoading, user } = useAuth()
  const location = useLocation()

  if (isLoading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-canvas text-xs text-[#92938d]">
        Verifying session...
      </div>
    )
  }

  if (!isAuthenticated) {
    return <Navigate to="/login" state={{ from: location }} replace />
  }

  if (Array.isArray(allowedRoles) && allowedRoles.length > 0) {
    const role = String(user?.role || '').toLowerCase()
    if (!allowedRoles.includes(role)) {
      return (
        <main className="mx-auto flex min-h-[70vh] max-w-md flex-col items-center justify-center px-5 text-center">
          <span className="mb-4 grid h-12 w-12 place-items-center rounded-2xl border border-red-400/20 bg-red-400/10 text-red-300">
            <ShieldAlert size={22} />
          </span>
          <h1 className="font-display text-xl font-bold text-[#f0f0ea]">Access Restricted</h1>
          <p className="mt-2 text-xs leading-5 text-[#92938d]">
            Your account role does not have permission to access this interface.
          </p>
          <Link
            to="/"
            className="mt-5 rounded-xl border border-line bg-[#171815] px-4 py-2 text-xs font-semibold text-lime transition hover:border-lime/40"
          >
            Return to Dashboard
          </Link>
        </main>
      )
    }
  }

  return <Outlet />
}
