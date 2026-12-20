import { screen } from '@testing-library/react-native';
import { ApiError } from '../../../api/client';
import { listOpenAll, listPendingPayment } from '../../../api/endpoints/managerTickets';
import { listTickets } from '../../../api/endpoints/tickets';
import { useConnectionStore } from '../../../realtime/socket';
import { renderWithProviders } from '../../../test/utils';
import { TicketsScreen } from '../TicketsScreen';

jest.mock('expo-router', () => ({ useRouter: () => ({ push: jest.fn() }), useLocalSearchParams: () => ({}) }));
jest.mock('../../../api/endpoints/managerTickets');
jest.mock('../../../api/endpoints/tickets');

const err403 = (code: string) => new ApiError({ status: 403, code, message: 'x' });

beforeEach(() => {
  jest.clearAllMocks();
  useConnectionStore.setState({ state: 'connected', lastConnectedAt: Date.now() });
  (listOpenAll as jest.Mock).mockResolvedValue([]);
  (listPendingPayment as jest.Mock).mockResolvedValue([]);
});

describe('TicketsScreen 403 handling', () => {
  it('a role 403 shows the "only managers" empty state', async () => {
    (listOpenAll as jest.Mock).mockRejectedValue(err403('FORBIDDEN'));
    await renderWithProviders(<TicketsScreen />);
    expect(await screen.findByTestId('tickets-forbidden', {}, { timeout: 4000 })).toBeTruthy();
  });

  it.each(['LICENSE_LOCKED', 'LICENSE_READ_ONLY'])('a %s 403 shows the licence message, not the role message', async (code) => {
    (listOpenAll as jest.Mock).mockRejectedValue(err403(code));
    await renderWithProviders(<TicketsScreen />);
    expect(await screen.findByText(/La licencia del sistema venció/, {}, { timeout: 4000 })).toBeTruthy();
    expect(screen.queryByTestId('tickets-forbidden')).toBeNull();
    expect(screen.getByText('Licencia del sistema')).toBeTruthy();
    expect(screen.queryByText('Algo salió mal')).toBeNull();
  });
});

describe('TicketsScreen staff label', () => {
  it('an open STAFF ticket without a table shows the staff label, not Rápido', async () => {
    (listOpenAll as jest.Mock).mockResolvedValue([{ id: 's1', resource_code: null, resource_status: null, customer_name: null, opened_at: '2026-11-05T20:00:00Z', item_count: 1, total_cents: 100 }]);
    (listTickets as jest.Mock).mockResolvedValue([{ id: 's1', ticket_type: 'STAFF', opened_by: 'u-1' }]);
    await renderWithProviders(<TicketsScreen />);
    expect(await screen.findByText('Consumo de personal', {}, { timeout: 4000 })).toBeTruthy();
    expect(screen.queryByText('Rápido')).toBeNull();
  });
});
