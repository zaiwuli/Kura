import { Check, Palette } from 'lucide-react'
import { KURA_THEME_GROUPS } from '@/lib/kura-themes'
import { cn } from '@/lib/utils'
import { useTheme } from '@/context/theme-provider'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'

export function ThemeSwitch() {
  const { theme, setTheme } = useTheme()

  return (
    <DropdownMenu modal={false}>
      <DropdownMenuTrigger asChild>
        <Button
          variant='ghost'
          size='icon'
          className='scale-95 rounded-full'
          aria-label='切换国风主题'
        >
          <Palette className='size-[1.15rem]' />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align='end' className='max-h-[75vh] w-56 overflow-y-auto'>
        <DropdownMenuLabel className='text-xs font-semibold tracking-wider text-muted-foreground'>
          国风主题
        </DropdownMenuLabel>
        {KURA_THEME_GROUPS.map((group, groupIndex) => (
          <DropdownMenuGroup key={group.id}>
            {groupIndex > 0 && <DropdownMenuSeparator />}
            <DropdownMenuLabel className='py-1 text-[11px] font-medium text-muted-foreground/80'>
              {group.label}
            </DropdownMenuLabel>
            {group.themes.map((item) => {
              const active = theme === item.id
              return (
                <DropdownMenuItem
                  key={item.id}
                  onSelect={() => setTheme(item.id)}
                  className={cn(
                    'flex items-center justify-between gap-2 rounded-md px-2 py-1.5',
                    active && 'bg-accent text-accent-foreground'
                  )}
                >
                  <span className='flex items-center gap-2.5'>
                    <span
                      className='flex items-center gap-1 rounded-full border border-border/80 px-1.5 py-1'
                      style={{ backgroundColor: item.bgBase }}
                      aria-hidden='true'
                    >
                      <span
                        className='size-2.5 rounded-full'
                        style={{ backgroundColor: item.accentPrimary }}
                      />
                      <span
                        className='size-2.5 rounded-full'
                        style={{ backgroundColor: item.accentSecondary }}
                      />
                    </span>
                    <span className='text-sm'>{item.name}</span>
                  </span>
                  {active && <Check className='size-4 text-primary' />}
                </DropdownMenuItem>
              )
            })}
          </DropdownMenuGroup>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
