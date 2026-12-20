import { useState } from "react";
import { RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { refreshData } from "@/lib/refresh-data";
import { limparCacheDados } from "@/lib/dados-remotos";
import { atualizarDadosDrive } from "@/lib/dados-drive";

/**
 * Botão "Atualizar dados".
 *
 * Em desenvolvimento: regenera os JSON a partir das planilhas .xlsx
 * (server function que roda o Python local) e recarrega a página.
 *
 * Em produção: baixa as planilhas do Google Drive de novo e recalcula o DRE
 * (dados-drive.ts). O cache do repo de dados é limpo junto, para o caso de o
 * Drive falhar e a página cair no plano B com dado fresco.
 */
export function RefreshDataButton() {
  const [loading, setLoading] = useState(false);
  const isProd = import.meta.env.PROD;

  async function handleClick() {
    if (loading) return;
    setLoading(true);
    const tid = toast.loading(
      isProd ? "Buscando os dados mais recentes..." : "Atualizando dados das planilhas...",
    );
    try {
      if (isProd) {
        const [drive] = await Promise.all([atualizarDadosDrive(), limparCacheDados()]);
        if (drive.ok) {
          toast.success("Dado do Google Drive atualizado. Recarregando a página...", {
            id: tid,
            description: drive.mensagem,
          });
        } else {
          toast.warning("Recarregando com o último dado disponível...", {
            id: tid,
            description: drive.mensagem,
          });
        }
        setTimeout(() => window.location.reload(), 700);
        return;
      }

      const res = await refreshData();
      if (res.ok) {
        toast.success(res.message, { id: tid, description: "Recarregando a página..." });
        // Pequeno atraso para o toast ser visível antes do reload.
        setTimeout(() => window.location.reload(), 700);
      } else {
        toast.error(res.message, { id: tid });
      }
    } catch (err) {
      toast.error("Erro inesperado ao atualizar.", {
        id: tid,
        description: err instanceof Error ? err.message : undefined,
      });
    } finally {
      setLoading(false);
    }
  }

  return (
    <Button
      type="button"
      variant="outline"
      size="sm"
      onClick={handleClick}
      disabled={loading}
      title={
        isProd
          ? "Baixar as planilhas do Google Drive e recalcular o DRE agora"
          : "Ler as planilhas .xlsx e regenerar os dados do dashboard"
      }
      className="w-full justify-start"
    >
      <RefreshCw className={loading ? "animate-spin" : undefined} />
      {loading ? "Atualizando..." : "Atualizar dados"}
    </Button>
  );
}
