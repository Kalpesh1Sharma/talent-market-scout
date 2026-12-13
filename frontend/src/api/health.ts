import { useQuery } from '@tanstack/react-query'
import { api, keys } from './client'

export function useHealth() {
  return useQuery({ queryKey: keys.health, queryFn: ({ signal }) => api.health(signal), staleTime: 60_000 })
}
