'use client'

import { useTranslations } from 'next-intl'

import { Icon } from '@/components/kit/Icon'
import { Modal } from '@/components/kit/Modal'
import { Button } from '@/components/ui/Button'

interface LogoutConfirmationProps {
  open: boolean
  pending?: boolean
  onCancel: () => void
  onConfirm: () => void
}

export function LogoutConfirmation({ open, pending = false, onCancel, onConfirm }: LogoutConfirmationProps) {
  const t = useTranslations('account.settings')
  const close = () => { if (!pending) onCancel() }

  return (
    <Modal open={open} onClose={close} label={t('logoutTitle')} footer={
      <div className="flex gap-3">
        <Button type="button" className="flex-1 h-12" autoFocus disabled={pending} onClick={close}>{t('logoutNo')}</Button>
        <Button type="button" variant="primary" className="flex-1 h-12" disabled={pending} onClick={onConfirm}>{t('logoutYes')}</Button>
      </div>
    }>
      <div className="p-8 text-center flex flex-col items-center gap-3">
        <span className="w-20 h-20 rounded-full bg-primary text-primary-ink grid place-items-center"><Icon name="check" size={40} /></span>
        <p className="mt-2 text-[20px] font-semibold text-ink">{t('logoutTitle')}</p>
        <p className="text-[14px] text-soft">{t('logoutBody')}</p>
      </div>
    </Modal>
  )
}
