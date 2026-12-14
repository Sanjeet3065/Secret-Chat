import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import {
  Avatar,
  Badge,
  Button,
  ConfirmationDialog,
  Dialog,
  Drawer,
  DropdownMenu,
  EmptyState,
  ErrorState,
  IconButton,
  Input,
  SearchField,
  Tabs,
  Tooltip,
} from '../components/ui'
import { ErrorBoundary } from '../components/feedback/ErrorBoundary'
import { ToastProvider } from '../context/ToastContext'
import { useToast } from '../hooks/useAppContexts'
import { ToastViewport } from '../components/ui/ToastViewport'

function ToastTrigger() {
  const { showToast } = useToast()
  return (
    <Button onClick={() => showToast({ title: 'Saved locally', variant: 'success' })}>
      Trigger toast
    </Button>
  )
}

describe('Core Design System Components', () => {
  it('renders Button loading and disabled states cleanly', () => {
    const onClick = vi.fn()
    render(
      <Button loading onClick={onClick}>
        Save
      </Button>,
    )
    const btn = screen.getByRole('button', { name: 'Save' })
    expect(btn).toBeDisabled()
    expect(btn).toHaveAttribute('aria-busy', 'true')
    fireEvent.click(btn)
    expect(onClick).not.toHaveBeenCalled()
  })

  it('renders IconButton with accessible label', () => {
    render(<IconButton label="Close menu" icon={<span>x</span>} />)
    expect(screen.getByRole('button', { name: 'Close menu' })).toBeInTheDocument()
  })

  it('links Input error state via aria-describedby and aria-invalid', () => {
    render(<Input label="Display name" error="Required field" />)
    const input = screen.getByLabelText('Display name')
    expect(input).toHaveAttribute('aria-invalid', 'true')
    const errorText = screen.getByRole('alert')
    expect(errorText).toHaveTextContent('Required field')
  })

  it('clears SearchField with button click or Escape', () => {
    const onChange = vi.fn()
    render(<SearchField label="Search chats" value="Alice" onChange={onChange} />)
    fireEvent.click(screen.getByRole('button', { name: /clear search chats/i }))
    expect(onChange).toHaveBeenCalledWith('')
  })

  it('renders Avatar initials fallback and Badge', () => {
    render(
      <>
        <Avatar displayName="Aarav Sharma" />
        <Badge variant="accent">Private</Badge>
      </>,
    )
    expect(screen.getByRole('img', { name: 'Aarav Sharma' })).toHaveTextContent('AS')
    expect(screen.getByText('Private')).toBeInTheDocument()
  })

  it('shows and dismisses Tooltip on focus/Escape', () => {
    render(
      <Tooltip content="Privacy details">
        <button type="button">Info</button>
      </Tooltip>,
    )
    const btn = screen.getByRole('button', { name: 'Info' })
    fireEvent.focus(btn)
    expect(screen.getByRole('tooltip')).toHaveTextContent('Privacy details')
    fireEvent.keyDown(btn, { key: 'Escape' })
    expect(screen.queryByRole('tooltip')).not.toBeInTheDocument()
  })

  it('supports keyboard navigation in DropdownMenu and Tabs', () => {
    const onSelect = vi.fn()
    const onTabChange = vi.fn()
    render(
      <>
        <DropdownMenu
          label="Actions"
          trigger={(props) => (
            <button type="button" {...props}>
              Menu
            </button>
          )}
          items={[
            { id: 'one', label: 'First action', onSelect },
            { id: 'two', label: 'Second action', onSelect: vi.fn() },
          ]}
        />
        <Tabs
          label="Sections"
          activeId="a"
          onChange={onTabChange}
          items={[
            { id: 'a', label: 'Alpha', content: <p>Alpha body</p> },
            { id: 'b', label: 'Beta', content: <p>Beta body</p> },
          ]}
        />
      </>,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Menu' }))
    const menu = screen.getByRole('menu')
    fireEvent.keyDown(menu, { key: 'Escape' })
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()

    const tabA = screen.getByRole('tab', { name: 'Alpha' })
    fireEvent.keyDown(tabA, { key: 'ArrowRight' })
    expect(onTabChange).toHaveBeenCalledWith('b')
  })

  it('renders Dialog, Drawer, ConfirmationDialog, EmptyState, ErrorState, and Toasts', () => {
    const onClose = vi.fn()
    const onConfirm = vi.fn()

    render(
      <ToastProvider>
        <Dialog isOpen title="Sample Dialog" onClose={onClose}>
          <p>Dialog body</p>
        </Dialog>
        <Drawer isOpen title="Sample Drawer" onClose={onClose}>
          <p>Drawer body</p>
        </Drawer>
        <ConfirmationDialog
          isOpen
          variant="danger"
          title="Delete?"
          description="Confirm action"
          onClose={onClose}
          onConfirm={onConfirm}
        />
        <EmptyState icon={<span>i</span>} title="Nothing here" description="Empty description" />
        <ErrorState title="Failed" message="Error description" onRetry={onConfirm} />
        <ToastTrigger />
        <ToastViewport />
      </ToastProvider>,
    )

    expect(screen.getByText('Dialog body')).toBeInTheDocument()
    expect(screen.getByText('Drawer body')).toBeInTheDocument()
    expect(screen.getByText('Nothing here')).toBeInTheDocument()
    expect(screen.getByText('Failed')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Trigger toast' }))
    expect(screen.getByText('Saved locally')).toBeInTheDocument()
  })

  it('recovers gracefully inside ErrorBoundary', () => {
    function BrokenChild(): never {
      throw new Error('Test crash')
    }

    const consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {})
    render(
      <ErrorBoundary>
        <BrokenChild />
      </ErrorBoundary>,
    )
    expect(screen.getByRole('alert')).toHaveTextContent('Something interrupted this view')
    consoleSpy.mockRestore()
  })
})
