import { Navigate, Outlet } from 'react-router-dom';

import { useAuth } from '../context/AuthContext';

export function AdminRoute() {
  const { user } = useAuth();
  const isAdmin = Boolean(user?.is_staff || user?.is_superuser);
  if (!isAdmin) return <Navigate to="/dashboard" replace />;
  return <Outlet />;
}
