export default function NotificationSection({ config, setConfig, SoundNotificationControl }: any) {
  return <section className="gen-form-section" aria-label="Notificación sonora">
    <h2 className="gen-section-title">Notificación sonora</h2>
      <SoundNotificationControl
        enabled={!!config.notification_sound_enabled}
        onChange={(v) => setConfig({ notification_sound_enabled: v })}
      />  </section>
}
