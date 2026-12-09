import { throwApiError } from './api';

export type Provider = { key: string; name: string };
export type Account = {
  id: string;
  username: string;
  email: string;
  email_verified: boolean;
  password_enabled: boolean;
  providers: Provider[];
};

export async function accountApi<T>(path: string, method = 'GET', data?: object): Promise<T> {
  const response = await fetch(`/api/auth${path}`, {
    method,
    headers: data ? { 'Content-Type': 'application/json' } : undefined,
    body: data ? JSON.stringify(data) : undefined,
    cache: 'no-store'
  });
  if (!response.ok) await throwApiError(response);
  return await response.json() as T;
}
