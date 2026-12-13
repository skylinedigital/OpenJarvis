import {
  BarChart3,
  Bot,
  Brain,
  CalendarClock,
  Crown,
  Database,
  MessageSquare,
  Network,
  Radar,
  Rocket,
  ScrollText,
  Settings,
} from 'lucide-react';

export const PRIMARY_NAV = [
  { path: '/cos', icon: Crown, label: 'Master CoS' },
  { path: '/', icon: MessageSquare, label: 'Chat' },
  { path: '/dashboard', icon: BarChart3, label: 'Dashboard' },
  { path: '/data-sources', icon: Database, label: 'Data Sources' },
  { path: '/agents', icon: Bot, label: 'Agents' },
  { path: '/argus', icon: Radar, label: 'Argus' },
  { path: '/meetings', icon: CalendarClock, label: 'Meetings' },
  { path: '/brain', icon: Brain, label: 'Brain' },
  { path: '/neural', icon: Network, label: 'Central Brain' },
  { path: '/logs', icon: ScrollText, label: 'Logs' },
  { path: '/settings', icon: Settings, label: 'Settings' },
  { path: '/get-started', icon: Rocket, label: 'Get Started' },
];
